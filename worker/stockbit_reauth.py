"""
stockbit_reauth.py — Interactive Stockbit Re-Auth & Neon DB Session Sync
========================================================================
Membuka browser Chrome terlihat (persistent profile ~/.stockbit_chrome_profile)
agar Mas Dhika dapat login & approve 2FA Stockbit secara aman tanpa menyimpan
password di dalam kode, lalu otomatis menangkap access_token + refresh_token
dan menyimpannya ke tabel `auth_sessions` di Neon DB (via HTTPS /sql agar tetap
tembus walaupun TCP port 5432 diblokir jaringan lokal).

Usage:
    python worker/stockbit_reauth.py
"""

from __future__ import annotations

import base64
import json
import os
import re
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional, Tuple

import requests
from dotenv import dotenv_values

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


def decode_jwt_claims(token: str) -> dict:
    """Decode payload JWT (tanpa verifikasi signature)."""
    if not token or "." not in token:
        return {}
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
        return claims if isinstance(claims, dict) else {}
    except Exception:
        return {}


def scan_string_for_jwts(val: str, source_label: str, found_dict: Dict[str, str]) -> None:
    """Cari seluruh token JWT di string mentah, URL-decoded, dan base64-decoded."""
    if not val or not isinstance(val, str):
        return
    candidates = [val]
    try:
        unq = urllib.parse.unquote(val)
        if unq != val:
            candidates.append(unq)
    except Exception:
        pass

    for candidate_str in candidates:
        for m in _JWT_RE.findall(candidate_str):
            found_dict.setdefault(m, source_label)
        try:
            padded = candidate_str + "=" * (-len(candidate_str) % 4)
            decoded = base64.b64decode(padded).decode("utf-8", errors="ignore")
            decoded_unq = urllib.parse.unquote(decoded)
            for m in _JWT_RE.findall(decoded_unq):
                found_dict.setdefault(m, f"{source_label}(b64)")
        except Exception:
            pass


def _is_stockbit_main_jwt(claims: dict) -> bool:
    """Filter ketat agar token eIPO/sekunder tidak tertukar dengan token sesi utama Stockbit."""
    if not claims:
        return False
    if claims.get("iss") == "STOCKBIT":
        return True
    data = claims.get("data") or {}
    return isinstance(data, dict) and ("uid" in data)


def extract_best_stockbit_tokens(
    found_tokens: Dict[str, str],
) -> Tuple[Optional[str], int, Optional[str], int]:
    """
    Pilih pasangan (access_token, access_exp, refresh_token, refresh_exp) Stockbit terbaru.
    Token non-Stockbit (mis. eipoToken / eipoRefreshToken) diabaikan.
    """
    best_access: Optional[Tuple[int, str]] = None
    best_refresh: Optional[Tuple[int, str]] = None

    for tok in found_tokens:
        claims = decode_jwt_claims(tok)
        if not _is_stockbit_main_jwt(claims):
            continue
        data_claim = claims.get("data") or {}
        typ = str((data_claim.get("typ") if isinstance(data_claim, dict) else None) or claims.get("typ") or "access").lower()
        try:
            exp = int(claims.get("exp") or 0)
            iat = int(claims.get("iat") or 0)
        except (TypeError, ValueError):
            continue
        lifetime_h = (exp - iat) / 3600.0 if (exp and iat) else 0.0

        # Abaikan token berumur sangat pendek (< 1 jam) seperti token partner eIPO
        if 0 < lifetime_h < 1.0:
            continue

        if typ == "refresh" or lifetime_h > 36.0:
            if best_refresh is None or exp > best_refresh[0]:
                best_refresh = (exp, tok)
        else:
            if best_access is None or exp > best_access[0]:
                best_access = (exp, tok)

    access_exp, access_tok = best_access if best_access else (0, None)
    refresh_exp, refresh_tok = best_refresh if best_refresh else (0, None)
    return access_tok, access_exp, refresh_tok, refresh_exp


def verify_access_token(access_token: str, user_agent: str = _DEFAULT_UA) -> bool:
    """Validasi token secara read-only lewat endpoint ringan emitten info."""
    if not access_token:
        return False
    headers = {
        "Authorization": f"Bearer {access_token}",
        "User-Agent": user_agent or _DEFAULT_UA,
        "Origin": "https://stockbit.com",
        "Referer": "https://stockbit.com/",
        "Accept": "application/json",
    }
    try:
        r = requests.get(
            "https://exodus.stockbit.com/emitten/BBCA/info",
            headers=headers,
            timeout=15,
        )
        return r.status_code == 200
    except Exception:
        return False


def _load_database_url() -> str:
    dsn = os.environ.get("DATABASE_URL", "").strip()
    if dsn:
        return dsn
    env_path = os.path.join(_REPO_ROOT, ".env")
    if os.path.exists(env_path):
        vals = dotenv_values(env_path)
        return str(vals.get("DATABASE_URL") or "").strip()
    return ""


def save_session_to_neon_http(
    dsn: str,
    access_token: str,
    refresh_token: str,
    user_agent: str,
    access_exp: int,
    refresh_exp: int,
) -> bool:
    """Upsert sesi Stockbit ke tabel `auth_sessions` Neon DB via HTTPS /sql."""
    if not dsn or "@" not in dsn:
        return False
    try:
        host = dsn.split("@", 1)[1].split("/", 1)[0].split(":", 1)[0]
        sql_url = f"https://{host}/sql"
        headers = {"Neon-Connection-String": dsn, "Content-Type": "application/json"}
        query = """
            INSERT INTO auth_sessions
                (provider, access_token, refresh_token, user_agent, access_exp, refresh_exp, updated_at)
            VALUES
                ('stockbit', $1, $2, $3, $4, $5, NOW())
            ON CONFLICT (provider) DO UPDATE SET
                access_token = EXCLUDED.access_token,
                refresh_token = EXCLUDED.refresh_token,
                user_agent = EXCLUDED.user_agent,
                access_exp = EXCLUDED.access_exp,
                refresh_exp = EXCLUDED.refresh_exp,
                updated_at = NOW()
        """
        params = [
            (access_token or "").strip(),
            (refresh_token or "").strip(),
            (user_agent or _DEFAULT_UA).strip(),
            int(access_exp or 0),
            int(refresh_exp or 0),
        ]
        resp = requests.post(
            sql_url,
            headers=headers,
            json={"query": query, "params": params},
            timeout=20,
        )
        if resp.status_code == 200:
            return True
        print(f"⚠️ Neon HTTPS upsert gagal: HTTP {resp.status_code}")
    except Exception as e:
        print(f"⚠️ Neon HTTPS upsert error: {e}")
    return False


def _save_local_token_backup(
    access_token: str,
    refresh_token: str,
    user_agent: str,
    access_exp: int,
    refresh_exp: int,
) -> str:
    token_path = os.path.join(os.path.expanduser("~"), ".stockbit_tokens.json")
    tmp_path = f"{token_path}.{os.getpid()}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "access_token": access_token,
                "access_exp": access_exp,
                "refresh_token": refresh_token or "",
                "refresh_exp": refresh_exp,
                "user_agent": user_agent or _DEFAULT_UA,
                "updated_at": time.time(),
            },
            f,
            indent=2,
        )
    os.replace(tmp_path, token_path)
    return token_path


def _fmt_wib(unix_ts: int) -> str:
    if not unix_ts:
        return "N/A"
    wib = timezone(timedelta(hours=7))
    return datetime.fromtimestamp(unix_ts, tz=wib).strftime("%Y-%m-%d %H:%M WIB")


def _collect_browser_tokens(page, found_tokens: Dict[str, str]) -> None:
    try:
        for pkt in page.listen.steps(timeout=0.2):
            try:
                req_headers = pkt.request.headers or {}
                for hk, hv in req_headers.items():
                    if str(hk).lower() == "authorization":
                        scan_string_for_jwts(str(hv), "net_req", found_tokens)
                if pkt.response and pkt.response.body:
                    scan_string_for_jwts(str(pkt.response.body), "net_resp", found_tokens)
            except Exception:
                pass
    except Exception:
        pass

    try:
        cookies = page.cookies(all_domains=True, all_info=True)
        for c in cookies:
            scan_string_for_jwts(c.get("value", ""), f"cookie:{c.get('name')}", found_tokens)
    except Exception:
        pass

    for storage_name in ("localStorage", "sessionStorage"):
        try:
            js_str = page.run_js(
                f"const o={{}}; for(let i=0;i<{storage_name}.length;i++){{"
                f"const k={storage_name}.key(i); o[k]={storage_name}.getItem(k);}} "
                f"return JSON.stringify(o);"
            )
            if js_str:
                obj = json.loads(js_str)
                for k, v in obj.items():
                    scan_string_for_jwts(str(v), f"{storage_name}:{k}", found_tokens)
        except Exception:
            pass


def run_interactive_reauth(timeout_seconds: int = 180) -> bool:
    """Buka browser Chrome terlihat untuk login manual 1x lalu sinkronkan token baru ke Neon DB."""
    from DrissionPage import ChromiumPage, ChromiumOptions

    profile_dir = os.path.join(os.path.expanduser("~"), ".stockbit_chrome_profile")
    os.makedirs(profile_dir, exist_ok=True)

    co = ChromiumOptions()
    co.set_user_data_path(profile_dir)
    co.auto_port()
    co.set_argument("--disable-blink-features=AutomationControlled")
    co.set_argument("--no-sandbox")
    co.set_argument("--disable-gpu")
    co.set_argument("--window-size=1280,820")

    print("🌐 Membuka Chrome untuk login Stockbit (profil tersimpan)...")
    page = ChromiumPage(co)
    found_tokens: Dict[str, str] = {}
    logged_in = False
    user_agent = _DEFAULT_UA

    try:
        page.listen.start("stockbit.com")
        page.get("https://stockbit.com/login")
        time.sleep(3)
        print(
            f"👉 Silakan login Stockbit di jendela Chrome yang terbuka (dan approve 2FA di HP jika diminta). "
            f"Menunggu maks {timeout_seconds} detik..."
        )

        auth_pages = ("/login", "/register", "/trusted-device")
        start_ts = time.time()
        last_log = 0
        while time.time() - start_ts < timeout_seconds:
            cur_url = page.url or ""
            _collect_browser_tokens(page, found_tokens)
            if "stockbit.com" in cur_url and not any(p in cur_url for p in auth_pages):
                logged_in = True
                print(f"✅ Login terdeteksi: {cur_url}")
                break
            elapsed = int(time.time() - start_ts)
            if elapsed - last_log >= 15:
                last_log = elapsed
                print(f"   [{elapsed}s/{timeout_seconds}s] Menunggu selesai login...")
            time.sleep(1)

        if not logged_in:
            print("❌ Waktu tunggu habis sebelum login selesai.")
            return False

        # Pastikan cookie credentialStorage & request API exodus terekam
        time.sleep(2)
        print("🔄 Membuka halaman simbol BBCA untuk memastikan sesi JWT aktif...")
        page.get("https://stockbit.com/symbol/BBCA")
        time.sleep(4)
        _collect_browser_tokens(page, found_tokens)

        try:
            ua_js = page.run_js("return navigator.userAgent")
            if isinstance(ua_js, str) and ua_js.strip():
                user_agent = ua_js.strip()
        except Exception:
            pass
    finally:
        try:
            page.quit()
        except Exception:
            pass

    access_tok, access_exp, refresh_tok, refresh_exp = extract_best_stockbit_tokens(found_tokens)
    if not access_tok or not refresh_tok:
        print(
            f"❌ Gagal menangkap pasangan token lengkap "
            f"(access={bool(access_tok)}, refresh={bool(refresh_tok)})."
        )
        return False

    print(f"🔑 Token Stockbit tertangkap:")
    print(f"   • Access  exp : {_fmt_wib(access_exp)}")
    print(f"   • Refresh exp : {_fmt_wib(refresh_exp)}")

    if not verify_access_token(access_tok, user_agent):
        print("⚠️ Peringatan: verifikasi /emitten/BBCA/info tidak mengembalikan HTTP 200.")
        return False
    print("✅ Verifikasi live ke API Stockbit sukses (HTTP 200)!")

    # Simpan ke backup lokal
    local_path = _save_local_token_backup(
        access_tok, refresh_tok, user_agent, access_exp, refresh_exp
    )
    print(f"💾 Backup lokal tersimpan di: {local_path}")

    # Simpan ke Neon DB via HTTPS /sql
    dsn = _load_database_url()
    saved_db = False
    if "neon.tech" in dsn:
        saved_db = save_session_to_neon_http(
            dsn, access_tok, refresh_tok, user_agent, access_exp, refresh_exp
        )

    if not saved_db:
        try:
            worker_dir = os.path.dirname(os.path.abspath(__file__))
            if worker_dir not in sys.path:
                sys.path.insert(0, worker_dir)
            from db_config import save_auth_session
            saved_db = save_auth_session(
                provider="stockbit",
                access_token=access_tok,
                refresh_token=refresh_tok,
                user_agent=user_agent,
                access_exp=access_exp,
                refresh_exp=refresh_exp,
            )
        except Exception as e:
            print(f"⚠️ Fallback save_auth_session gagal: {e}")

    if saved_db:
        print("🎉 Sesi baru berhasil disinkronkan ke Neon DB (auth_sessions)!")
        print("   Silakan klik 'Run workflow' di GitHub Actions atau tunggu cron berikutnya.")
        return True

    print("❌ Token tersimpan lokal, tetapi gagal sinkron ke Neon DB.")
    return False


if __name__ == "__main__":
    ok = run_interactive_reauth()
    sys.exit(0 if ok else 1)
