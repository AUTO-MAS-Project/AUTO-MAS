import re
from types import SimpleNamespace

import numpy as np
import pytest

from app.task.OkNte.tools import account_switch as switch

_TITLE = ("进入游戏", (900, 916, 120, 32))
_BADGE = ("适龄提示", (40, 50, 80, 22))
_SPLASH = ("健康游戏忠告", (760, 250, 400, 44))
_STUDIO = ("Hotta Studio", (830, 280, 260, 48))
_ACCOUNT = ("130*****6220", (870, 480, 180, 32))
_PANEL = ("使用 其他方式登录", (860, 730, 200, 32))
_TARGET_ACCOUNT = ("131*****7389", (870, 560, 180, 32))
_OVERLAY_ACCOUNT = (_TARGET_ACCOUNT[0], (1480, 360, 180, 32))
_LOGIN_BUTTON = ("登 录", (920, 640, 80, 30))
_OVERLAY_LOGIN = ("登录", (1480, 460, 80, 30))
_LOGIN_FAILURE = ("登录失败", (1120, 360, 100, 32))
_PROMPT = ("是否确认退出当前账号？", (800, 460, 320, 30))
_CONFIRM = ("确 认", (1040, 570, 80, 30))
_CONFIRM_POINT = (1080, 585)


@pytest.fixture
def replay(monkeypatch):
    def setup(frames, *, signatures=None, lost_on=None, stub_selection=True):
        now = 0.0
        captures = []
        ocr_calls = []
        clicks = []
        selections = []
        signatures = tuple(range(len(frames))) if signatures is None else signatures

        def sleep(seconds):
            nonlocal now
            now += seconds

        def capture(hwnd, *, activate):
            assert not activate
            index = len(captures)
            captures.append((hwnd, now))
            if index == lost_on:
                raise RuntimeError("window closed")
            index = min(index, len(frames) - 1)
            # Only pixels at 40-pixel strides contribute to the frame signature.
            return np.array([[signatures[index], index]], dtype=np.uint8)

        def ocr(frame, roi=None):
            index = int(frame[0, 1])
            ocr_calls.append((index, now))
            return list(frames[index])

        def click_point(hwnd, x, y, *, after_sleep):
            clicks.append((hwnd, (x, y), len(captures), now))
            sleep(after_sleep)

        def click_box(hwnd, box, *, after_sleep):
            x, y, width, height = box
            click_point(hwnd, x + width / 2, y + height / 2, after_sleep=after_sleep)

        monkeypatch.setattr(switch, "_monotonic", lambda: now)
        monkeypatch.setattr(switch, "_sleep", sleep)
        monkeypatch.setattr(switch, "_capture_window", capture)
        monkeypatch.setattr(switch, "_tool_ocr", SimpleNamespace(ocr_image=ocr))
        monkeypatch.setattr(switch, "_click_point", click_point)
        monkeypatch.setattr(switch, "_click_box", click_box)
        monkeypatch.setattr(switch, "IS_WINDOWS", True)
        monkeypatch.setattr(switch, "pyautogui", SimpleNamespace(), raising=False)
        monkeypatch.setattr(
            switch,
            "win32gui",
            SimpleNamespace(error=OSError, IsWindow=lambda hwnd: hwnd != 1),
            raising=False,
        )
        monkeypatch.setattr(switch, "dismiss_screensaver", lambda: None)
        monkeypatch.setattr(switch, "_find_game_hwnd", lambda **kwargs: 1)
        monkeypatch.setattr(switch, "_activate_window", lambda hwnd: None)
        monkeypatch.setattr(switch, "_save_error_screenshot", lambda hwnd: None)
        if stub_selection:
            monkeypatch.setattr(
                switch,
                "_select_and_login",
                lambda hwnd, suffix, on_log: selections.append((hwnd, suffix)),
            )
        return SimpleNamespace(
            captures=captures,
            ocr_calls=ocr_calls,
            clicks=clicks,
            selections=selections,
            now=lambda: now,
        )

    return setup


def test_startup_overlay_replay_clicks_only_after_stable_title(replay):
    run = replay(
        [
            [("进入游戏模式", (1522, 858, 160, 32))],
            [_SPLASH],
            [("警告：请在游戏前详阅", (720, 400, 480, 40))],
            [("版本 1.5.10", (20, 1020, 180, 20)), ("资源加载", (900, 950, 120, 30))],
            [_TITLE],
            [_TITLE],
            [_PANEL],
        ],
        signatures=[0, 1, 2, 3, 4, 4, 5],
    )
    assert switch.account_switch("13000006220")
    assert run.clicks == [(1, switch._LOGOUT_ICON_POINT, 6, pytest.approx(12.6))]
    assert [index for index, _ in run.ocr_calls] == list(range(7))
    assert run.selections == [(1, "6220")]


@pytest.mark.parametrize(
    "items",
    [
        [_BADGE],
        [("进入游戏", (1210, 916, 120, 32))],
        [("进入游戏模式", _TITLE[1])],
        [_TITLE, _SPLASH],
        [_TITLE, _STUDIO],
        [("进入游戏", (900, 980, 120, 32))],
    ],
)
def test_non_actionable_title_frames_do_not_release_startup(replay, items):
    run = replay([items, [_PANEL]])
    assert switch._wait_for_actionable_state(1, lambda msg: None) == (1, "login_panel")
    assert len(run.captures) == 2
    assert run.now() == 3


@pytest.mark.parametrize(
    "items",
    [
        [_TITLE, _BADGE],
        [_TITLE, ("CPUUTL适龄提示", _BADGE[1])],
        [("进 入\t游 戏", _TITLE[1])],
        [_TITLE, ("版本 1.5.10 / 资源", (20, 1020, 220, 20))],
    ],
)
def test_actionable_title_uses_button_and_accepts_overlays(replay, items):
    run = replay([items, items], signatures=[0, 0])
    assert switch._wait_for_actionable_state(1, lambda msg: None) == (1, "title")
    assert run.ocr_calls == [(0, 0), (1, pytest.approx(0.6))]


@pytest.mark.parametrize("panel", [[_PANEL], [_TITLE, _STUDIO, _ACCOUNT]])
def test_existing_panel_goes_directly_to_account_selection(replay, panel):
    run = replay([panel, [_TITLE]])
    assert switch.account_switch("6220")
    assert len(run.captures) == 1
    assert run.clicks == []
    assert run.selections == [(1, "6220")]


def test_login_panel_on_title_verification_frame_takes_priority(replay):
    run = replay([[_TITLE], [_TITLE, _STUDIO, _ACCOUNT]], signatures=[0, 0])
    assert switch.account_switch("6220")
    assert run.ocr_calls == [(0, 0), (1, pytest.approx(0.6))]
    assert run.clicks == []
    assert run.selections == [(1, "6220")]


def test_interrupted_title_confirmation_restarts_on_next_title(replay):
    run = replay([[_TITLE], [_TITLE, _SPLASH], [_TITLE], [_TITLE]])
    assert switch._wait_for_actionable_state(1, lambda msg: None) == (1, "title")
    assert [index for index, _ in run.ocr_calls] == [0, 1, 2, 3]


@pytest.mark.parametrize(
    ("response", "expected_points"),
    [
        ([[_PANEL]], [switch._LOGOUT_ICON_POINT]),
        (
            [
                [
                    _PROMPT,
                    ("确认", (800, 570, 80, 30)),
                    _CONFIRM,
                    ("确认", (1750, 700, 62, 37)),
                ],
                [_STUDIO, _ACCOUNT],
            ],
            [switch._LOGOUT_ICON_POINT, _CONFIRM_POINT],
        ),
        ([[_CONFIRM], [_PANEL]], [switch._LOGOUT_ICON_POINT]),
    ],
    ids=["direct-panel", "logout-confirm", "unrelated-confirm"],
)
def test_logout_response_only_clicks_confirmation_with_logout_prompt(
    replay, response, expected_points
):
    run = replay([[_TITLE], [_TITLE], *response])
    assert switch.account_switch("6220")
    assert [point for _, point, _, _ in run.clicks] == expected_points
    assert run.selections == [(1, "6220")]


def test_logout_retries_once_when_title_stays_stable(replay):
    run = replay([[_TITLE]] * 3 + [[_PROMPT, _CONFIRM], [_PANEL]])
    switch._open_account_panel(1, lambda msg: None)
    assert run.clicks == [
        (1, switch._LOGOUT_ICON_POINT, 0, 0),
        (1, switch._LOGOUT_ICON_POINT, 3, pytest.approx(3.5)),
        (1, _CONFIRM_POINT, 4, pytest.approx(4.5)),
    ]


def test_logout_without_response_times_out_after_only_one_retry(replay):
    run = replay([[_TITLE]])
    with pytest.raises(RuntimeError, match="未出现退出确认或登录面板"):
        switch._open_account_panel(1, lambda msg: None)
    assert [point for _, point, _, _ in run.clicks] == [switch._LOGOUT_ICON_POINT] * 2
    assert run.now() == pytest.approx(16.5)


@pytest.mark.parametrize("response", [[_PROMPT, _TITLE], [_STUDIO, _TITLE]])
def test_logout_retry_requires_two_unobstructed_title_frames(replay, response):
    run = replay([[_TITLE], [_TITLE], response, [_TITLE], [_PANEL]])
    switch._open_account_panel(1, lambda msg: None)
    assert [point for _, point, _, _ in run.clicks] == [switch._LOGOUT_ICON_POINT]


def test_static_frame_ocr_refresh_recovers_a_missed_title(replay):
    run = replay([[], [], [], [_TITLE], [_TITLE]], signatures=[0] * 5)
    assert switch._wait_for_actionable_state(1, lambda msg: None) == (1, "title")
    assert run.ocr_calls == [(0, 0), (3, 9), (4, pytest.approx(9.6))]


def test_ocr_refresh_does_not_extend_static_frame_stall_timeout(replay):
    run = replay([[_SPLASH]])
    with pytest.raises(RuntimeError, match="长时间无进展"):
        switch._wait_for_actionable_state(1, lambda msg: None)
    assert run.now() == 60
    assert [timestamp for _, timestamp in run.ocr_calls] == list(range(0, 60, 9))


def test_reacquired_window_requires_its_own_two_title_frames(replay, monkeypatch):
    run = replay([[_TITLE]] * 4, signatures=[0] * 4, lost_on=1)
    monkeypatch.setattr(switch, "_find_game_hwnd", lambda **kwargs: 2)
    assert switch._wait_for_actionable_state(1, lambda msg: None) == (2, "title")
    assert [hwnd for hwnd, _ in run.captures] == [1, 1, 2, 2]
    assert [index for index, _ in run.ocr_calls] == [0, 2, 3]


def test_login_success_requires_two_frames_without_panel_evidence(replay):
    run = replay([[], [_STUDIO], [], [_ACCOUNT], [], [], [_PANEL]])
    switch._wait_login_success(1)
    assert [index for index, _ in run.ocr_calls] == list(range(6))
    assert run.now() == 5


def test_find_login_button_requires_exact_text_inside_panel():
    distractions = [_OVERLAY_LOGIN, _LOGIN_FAILURE, _PANEL]
    assert switch._find_login_button(distractions) is None
    assert switch._find_login_button([*distractions, _LOGIN_BUTTON]) == _LOGIN_BUTTON[1]


def test_detect_current_account_uses_topmost_mask_inside_panel(replay):
    replay([[_OVERLAY_ACCOUNT], [_OVERLAY_ACCOUNT, _TARGET_ACCOUNT, _ACCOUNT]])
    assert switch._detect_current_account(1) is None
    assert switch._detect_current_account(1) == "6220"


def test_expand_account_list_counts_only_masks_inside_panel(replay):
    run = replay(
        [
            [_OVERLAY_ACCOUNT],
            [_OVERLAY_ACCOUNT, _ACCOUNT],
            [_OVERLAY_ACCOUNT, _TARGET_ACCOUNT, _ACCOUNT],
        ]
    )
    switch._expand_account_list(1)
    assert [(point, frame) for _, point, frame, _ in run.clicks] == [((960, 496), 2)]


def test_click_masked_account_scrolls_past_overlay_match(replay, monkeypatch):
    run = replay([[_OVERLAY_ACCOUNT, _ACCOUNT], [_OVERLAY_ACCOUNT, _TARGET_ACCOUNT]])
    scrolls = []
    monkeypatch.setattr(switch, "_scroll_list", scrolls.append)
    pattern = re.compile(r"\d+\*+7389")
    assert switch._click_masked_account(1, pattern, lambda msg: None)
    assert scrolls == [1]
    assert [(point, frame) for _, point, frame, _ in run.clicks] == [((960, 576), 2)]


def test_select_and_login_ignores_overlay_ocr(replay):
    collapsed = [_OVERLAY_ACCOUNT, _OVERLAY_LOGIN, _ACCOUNT]
    expanded = [*collapsed, _TARGET_ACCOUNT]
    selected = [
        _OVERLAY_ACCOUNT,
        _OVERLAY_LOGIN,
        (_ACCOUNT[0], _TARGET_ACCOUNT[1]),
        (_TARGET_ACCOUNT[0], _ACCOUNT[1]),
        _LOGIN_FAILURE,
        _PANEL,
        _LOGIN_BUTTON,
    ]
    run = replay(
        [collapsed, expanded, expanded, selected, selected, [], []],
        stub_selection=False,
    )
    messages = []
    switch._select_and_login(1, "7389", messages.append)
    assert [point for _, point, _, _ in run.clicks] == [
        (960, 496),
        (960, 576),
        (960, 655),
    ]
    assert messages == ["已选择账号 ****7389，当前显示 ****7389", "登录成功：****7389"]
