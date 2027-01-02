"""메인 윈도우 탭 구성 테스트.

분석 / 내 계좌 / 공모주 3탭. 자동 운용·뉴스 자동매매·전략 채팅은 10/11 에 뺐다(실제 돈과 무관).
공모주 탭은 12/29 추가(일정·판정·기록 — 주문 없음).
기존 메서드·메뉴·상태바가 살아 있는지 함께 지킨다.
"""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QTabWidget  # noqa: E402

from alpha import core  # noqa: E402
from alpha import gui  # noqa: E402
from alpha import dialogs  # noqa: E402
from alpha.myaccount_widgets import MyAccountTab  # noqa: E402


class _SilentMessageBox:
    """헤드리스 테스트에서 모달은 영원히 블로킹되므로 무해한 스텁으로 바꾼다."""

    Yes = 1
    No = 0

    @staticmethod
    def warning(*args, **kwargs):
        return None

    @staticmethod
    def information(*args, **kwargs):
        return None

    @staticmethod
    def critical(*args, **kwargs):
        return None

    @staticmethod
    def question(*args, **kwargs):
        return 0


@pytest.fixture(scope="module")
def qapp():
    yield QApplication.instance() or QApplication([])


@pytest.fixture
def offline(monkeypatch):
    """서버 없는 상태. GUI 생성 중 네트워크를 타지 않게 전부 막는다."""
    err = {"error": "서버에 연결할 수 없습니다"}
    monkeypatch.setattr(dialogs, "QMessageBox", _SilentMessageBox)
    monkeypatch.setattr(gui, "QMessageBox", _SilentMessageBox)
    monkeypatch.setattr(core, "server_health", lambda *a, **kw: dict(err))
    monkeypatch.setattr(core, "is_logged_in", lambda *a, **kw: False)
    monkeypatch.setattr(core, "_handle_request", lambda *a, **kw: dict(err))
    return err


@pytest.fixture
def window(qapp, offline):
    w = gui.AlphaGUI()
    yield w
    w.progress_timer.stop()
    w.health_timer.stop()
    for name in ("_health_worker", "_progress_worker"):
        worker = getattr(w, name, None)
        if worker is not None:
            worker.wait(5000)
    for tab in (w.tabs.widget(i) for i in range(w.tabs.count())):
        for worker in list(getattr(tab, "_workers", [])):
            worker.wait(3000)
    QApplication.processEvents()
    w.deleteLater()
    # deleteLater 는 이벤트 루프가 돌아야 실행된다. 안 돌리면 탭의 재시도 타이머가 뒤 테스트까지 살아
    # 작업 스레드를 띄우고, 열린 파일 수를 재는 테스트가 흔들린다.
    from PySide6.QtCore import QCoreApplication, QEvent
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def _tab_titles(w):
    return [w.tabs.tabText(i) for i in range(w.tabs.count())]


def _tab_widgets(w):
    return [w.tabs.widget(i) for i in range(w.tabs.count())]


# --- 탭 구성 ---


def test_central_widget_is_a_tab_widget(window):
    assert isinstance(window.centralWidget(), QTabWidget)
    assert window.centralWidget() is window.tabs


def test_has_analysis_my_account_and_ipo_tabs(window):
    titles = _tab_titles(window)
    assert window.tabs.count() == 3
    assert "분석" in titles[0] and "내 계좌" in titles[1] and "공모주" in titles[2], titles
    for gone in ("자동 운용", "뉴스", "전략"):
        assert not any(gone in t for t in titles), titles


def test_my_account_tab_is_present_and_typed(window):
    assert isinstance(window.tabs.widget(1), MyAccountTab)
    assert window.myaccount_tab is window.tabs.widget(1)


# --- 기존 요소 회귀 ---


def test_analysis_tab_keeps_existing_boxes(window):
    analysis = window.tabs.widget(0)
    titles = {
        box.title()
        for box in analysis.findChildren(gui.QGroupBox)
    }
    assert "작업 진행 상황" in titles
    assert len(titles) >= 4, titles


def test_existing_builder_methods_still_exist(window):
    for name in (
        "create_progress_box",
        "create_control_box",
        "create_analytics_box",
        "create_result_box",
        "create_status_bar",
        "check_progress",
    ):
        assert callable(getattr(window, name)), name


def test_menu_and_status_bar_survive(window):
    menus = [a.text() for a in window.menuBar().actions()]
    assert "계정" in menus
    assert window.statusBar is not None


def test_analysis_controls_still_reachable(window):
    # 분석 탭의 핵심 위젯들이 여전히 인스턴스 속성으로 남아 있어야 한다
    for name in ("result_text", "progress_bar", "progress_label"):
        assert hasattr(window, name), name


# --- 서버 없어도 크래시 없음 ---


def test_window_builds_without_server(window):
    assert window.windowTitle().startswith("Alpha")
    assert window.tabs.count() == 3



def test_slow_server_does_not_freeze_the_window(window, monkeypatch):
    """10/9 실측: 서버가 최대 9초 늦게 답하는 동안 화면 스레드가 기다려 앱이 '응답 없음'으로 굳었다."""
    import time

    def slow(*a, **kw):
        time.sleep(2.0)
        return {"status": "ok"}

    monkeypatch.setattr(core, "server_health", slow)
    # 서버가 '응답함'이 되면 시작 절차가 로그인 창을 모달로 띄워 테스트가 영영 멈춘다. 바로 닫히는 창으로.
    monkeypatch.setattr(gui, "LoginDialog", lambda *a, **k: type("D", (), {"exec": lambda self: 0})())
    while getattr(window, "_health_worker", None) is not None:   # 창을 만들 때 시작한 확인이 끝나길 기다린다
        QApplication.processEvents()
        time.sleep(0.02)
    start = time.monotonic()
    window._update_health_status()
    window._update_health_status()          # 지난 확인이 안 끝났으면 쌓지 않는다
    window.check_progress()
    assert time.monotonic() - start < 0.5   # 화면 스레드는 바로 돌아온다
    deadline = time.monotonic() + 6
    while getattr(window, "_health_worker", None) is not None and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.05)
    assert "서버 연결됨" in window.statusBar().currentMessage()
