"""
models.py — SQLAlchemy ORM Models
==================================
Definisi tabel untuk broker_summary dan bot_error_logs.
Tabel harga_saham & daftar_saham dibuat via raw SQL di db_config.py
karena pipeline menggunakan raw SQL untuk bulk operations.
"""

from sqlalchemy import Column, String, Date, BigInteger, Float, Integer
from sqlalchemy.orm import declarative_base

Base = declarative_base()


class BrokerSummary(Base):
    __tablename__ = 'broker_summary'

    id = Column(Integer, primary_key=True, autoincrement=True)
    ticker = Column(String(10), nullable=False, index=True)
    date = Column(Date, nullable=False, index=True)
    broker_code = Column(String(5), nullable=False)

    buy_vol = Column(BigInteger, default=0)
    buy_val = Column(Float, default=0.0)
    buy_avg = Column(Float, default=0.0)

    sell_vol = Column(BigInteger, default=0)
    sell_val = Column(Float, default=0.0)
    sell_avg = Column(Float, default=0.0)

    net_vol = Column(BigInteger, default=0)
    net_val = Column(Float, default=0.0)
