

import pytest as _pytest

# 손으로 돌리는 스크립트(무한 대기). 이름이 test_ 라 모으면 수집 단계에서 멈춘다 — CI 의 --ignore 와 같은 규칙.
collect_ignore = ["test_scheduler.py"]


@_pytest.fixture(autouse=True)
def _clear_kb_token_cache():
    """KB 토큰은 프로세스 안에서 공유된다. 테스트끼리 토큰이 새지 않게 비운다."""
    from alpha_server.brokers import kb_broker

    kb_broker._TOKENS.clear()
    yield
    kb_broker._TOKENS.clear()


@_pytest.fixture(autouse=True)
def _silence_notify(monkeypatch, tmp_path):
    """테스트가 실제 맥 알림센터·텔레그램을 울리거나 ~/AlphaModels 에 알림 상태를 쓰지 않게."""
    from alpha_server import notify

    monkeypatch.setattr(notify, "STATE_FILE", str(tmp_path / "notify_state.json"))
    monkeypatch.setattr(notify, "_macos", lambda title, body: False)
    monkeypatch.setattr(notify, "_telegram", lambda username, text: False)


@_pytest.fixture(autouse=True)
def _isolate_audit_and_risk_files(monkeypatch, tmp_path):
    """감사 로그·하루 매수 한도는 실계좌 서버가 쓰는 파일이다. 실측(11/1): 테스트가 실제 감사 로그에
    가짜 리밸런싱 52줄('u/my-kb')을 남겼다 — 해시 체인이라 지울 수도 없다."""
    from alpha_server import audit_log, risk_manager

    monkeypatch.setattr(audit_log, "LOG_FILE", str(tmp_path / "audit.log.jsonl"))
    monkeypatch.setattr(risk_manager, "STATE_FILE", str(tmp_path / "risk_state.json"))


@_pytest.fixture(autouse=True)
def _isolate_momentum_files(monkeypatch, tmp_path):
    """추세 주식 선정·소수점 불가 기록은 실계좌가 쓰는 파일이다. 테스트가 절대 건드리지 않게."""
    from alpha_server.autopilot import momentum

    monkeypatch.setattr(momentum, "PICKS_FILE", str(tmp_path / "momentum_picks.json"))
    monkeypatch.setattr(momentum, "UNBUYABLE_FILE", str(tmp_path / "momentum_unbuyable.json"))

    def _no_network(at, score="mom"):
        raise RuntimeError("테스트에서 S&P 500 시세를 받지 않는다")

    monkeypatch.setattr(momentum, "_fetch_scores", _no_network)


@_pytest.fixture(autouse=True)
def _isolate_ipo_files(monkeypatch, tmp_path):
    """공모주 일정·판정·내 청약 기록은 ~/AlphaModels/ipo 에 쌓인다. 테스트가 실제 기록을 건드리지 않게."""
    from alpha_server.ipo import store

    monkeypatch.setattr(store, "IPO_DIR", str(tmp_path / "ipo"))
    monkeypatch.delenv("DART_API_KEY", raising=False)


def pytest_sessionfinish(session, exitstatus):
    """Qt 위젯·작업 스레드를 파이썬 종료 전에 정리한다.

    CI(리눅스, offscreen)에서 테스트는 모두 통과한 뒤 인터프리터 종료 중 세그폴트(139)가 났다(10/9) —
    QApplication 보다 늦게 남은 위젯이 정리되며 생기는 PySide6 종료 순서 문제. 정리 후에도 CI 에선
    결과 코드를 그대로 들고 즉시 종료해 종료 단계 크래시가 결과를 덮지 않게 한다.
    """
    import gc
    import os
    import sys

    qtw = sys.modules.get("PySide6.QtWidgets")
    if qtw is not None:
        from PySide6.QtCore import QCoreApplication, QEvent, QThread

        app = qtw.QApplication.instance()
        if app is not None:
            for w in qtw.QApplication.topLevelWidgets():
                w.close()
                w.deleteLater()
            for obj in gc.get_objects():
                if isinstance(obj, QThread):
                    try:
                        obj.wait(3000)
                    except RuntimeError:
                        pass
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
            app.processEvents()
    gc.collect()
    session.config._alpha_exitstatus = int(exitstatus)


def pytest_unconfigure(config):
    """결과 요약이 찍힌 뒤. CI 에선 여기서 즉시 종료해 Qt 종료 단계 크래시가 결과를 덮지 않게."""
    import os
    import sys

    if os.getenv("CI") and hasattr(config, "_alpha_exitstatus"):
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(config._alpha_exitstatus)
