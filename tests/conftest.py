import socket
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest
from sqlmodel import Session, select

from backend.adapters.ports import Ports, Settings
from backend.pipeline import execute
from backend.store import Data

NOW = datetime.fromisoformat("2026-12-20T18:00:00+08:00")


@pytest.fixture(autouse=True)
def data(tmp_path, monkeypatch):
    def forbidden(*args):
        pytest.fail("禁止外联")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(socket.socket, "sendto", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setenv("LONEWOLF_DATA_DIR", str(tmp_path / "private"))
    return Data()


def rows(table):
    with Session(Data().engine) as s:
        return list(s.exec(select(table)))


def put(*objects):
    with Session(Data().engine) as s:
        s.add_all(objects)
        s.commit()


def post(key, body="模拟", minutes=1, **extra):
    return dict(
        topic_id=str(key),
        text=body,
        create_time=(NOW - timedelta(minutes=minutes)).isoformat(),
        **extra,
    )


def page(*posts):
    return {"topics": list(posts)}


def batch(*posts, version=1, ports=None, **options):
    ports = ports or Ports()
    ports.page = Mock(return_value=page(*posts, post("floor", minutes=5000)))
    ports.sleep = Mock()
    return execute(
        now=NOW,
        report_version=version,
        ports=ports,
        settings=Settings(zsxq=True, **options),
    )


def notice(
    code="000001", title="项目甲中标订单", body="含税一元，履约期一个月", key="A"
):
    return dict(
        ticker=code,
        announcement_id=key,
        title=title,
        body=body,
        official=True,
        anchor="第2页第3段" if body else "",
        published_at=NOW.isoformat(),
    )
