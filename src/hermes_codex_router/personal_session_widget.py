"""Personal chat session status widget («Пульс сессии») for private bot topics.

Supports Telegram Bot API 10.4/10.5 Profile 1 widgets (`sendWidget` and
`editMessageWidgetData`) scoped per `(personal.chat_id, thread_id)`, with
automatic fallback to an edited HTML status card when Telegram returns
`INPUT_MEDIA_WIDGET_NOT_ALLOWED`. Reuses `topic_panels` (schema 60) partitioned
by `chat_id >= PERSONAL_BASE`, requiring zero SQLite schema migrations.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from .antigravity_usage import AntigravityUsageStatus
from .claude_usage import format_tokens, last_context_tokens, remaining_context_estimate
from .claude_usage_state import ClaudeUsageStatus
from .diagnostic_log import survived
from .hub_config import AgentDefinition, HubConfig
from .personal_chats import PERSONAL_BASE, PersonalChat, for_chat
from .provider_telemetry import load_antigravity_telemetry
from .routing import parse_command
from .state import HubState
from .telegram import TelegramError, TopicCallback, TopicMessage
from .topic_panel_sender import (
    PANEL_ACTIVE_SECONDS,
    PANEL_IDLE_SECONDS,
    PANEL_SCAN_SECONDS,
    PanelTelegram,
    TopicPanelSender,
    panel_agent_names,
)
from .topic_panel_snapshot import read_panel_snapshot
from .topic_panel_state import PanelOperation, TopicPanelStore
from .topic_panel_view import PANEL_REFRESH_PREFIX, PANEL_TIMEZONE, Headline, panel_keyboard

PERSONAL_WIDGET_USAGE = "Используйте /widget, /widget pin или /widget off без вложений."
_REFRESH_RE = re.compile(re.escape(PANEL_REFRESH_PREFIX) + r"([1-9][0-9]{0,17})")
_GENERIC_TITLES = frozenset({"direct", "general"})

# Telegram Bot API 10.4 Profile 1 compliant HTML:
# <= 32768 B raw UTF-8, <= 4096 B zlib-9, no forbidden controls/scroll/vh/logical CSS.
PERSONAL_WIDGET_HTML = """<style>
*{box-sizing:border-box;margin:0;padding:0;font-family:system-ui,-apple-system,sans-serif}
body{padding:10px 12px;color:var(--tg-theme-text-color,#1c1c1e);background:transparent}
.hd{display:flex;justify-content:space-between;align-items:baseline;gap:8px;margin-bottom:6px}
.tt{font-size:14px;font-weight:700;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.st{font-size:12px;font-weight:600;white-space:nowrap;color:var(--tg-theme-hint-color,#6c6c70)}
.sb{font-size:12px;margin-bottom:8px;color:var(--tg-theme-subtitle-text-color,#555)}
.mt{margin-bottom:7px}
.mr{display:flex;justify-content:space-between;font-size:11px;margin-bottom:3px}
.tr{height:6px;border-radius:3px;background:rgba(128,128,128,.2);overflow:hidden}
.fl{height:6px;border-radius:3px;background:var(--tg-theme-button-color,#2481cc)}
.w{background:#e09b00}.d{background:#d93829}
.ch{display:flex;flex-wrap:wrap;gap:4px;margin-top:8px}
.cp{font-size:10px;padding:2px 6px;border-radius:8px;background:rgba(128,128,128,.14)}
</style>
<div class="hd"><div class="tt" id="t"></div><div class="st" id="s"></div></div>
<div class="sb" id="m"></div>
<div class="mt"><div class="mr"><span>Контекст</span><span id="cl"></span></div>
<div class="tr" id="ct"><div class="fl" id="cf"></div></div></div>
<div class="mt"><div class="mr"><span>Лимиты</span><span id="ql"></span></div>
<div class="tr" id="qt"><div class="fl" id="qf"></div></div></div>
<div class="ch" id="b"></div>
<script>
const W=window.TelegramWidget,$=i=>document.getElementById(i);
function bar(tr,fl,p){
  if(p===null||p===undefined){$(tr).style.display='none';return;}
  $(tr).style.display='block';
  const el=$(fl),v=Math.max(0,Math.min(100,Number(p)));
  el.style.width=v+'%';
  el.className='fl'+(v<=10?' d':v<=25?' w':'');
}
function draw(){
  const d=JSON.parse(W.chatData||'{}');
  $('t').textContent=d.t||'Пульс сессии';
  $('s').textContent=d.s||'';
  $('m').textContent=d.m||'';
  $('cl').textContent=d.cl||'н/д';
  $('ql').textContent=d.ql||'н/д';
  bar('ct','cf',d.cp);
  bar('qt','qf',d.qp);
  const box=$('b');box.textContent='';
  for(const x of (d.b||[])){
    const s=document.createElement('span');
    s.className='cp';s.textContent=x;box.appendChild(s);
  }
}
W.onEvent('chatDataChanged',draw);draw();
</script>"""

_HEADLINE_RU: dict[Headline, str] = {
    "needs_owner": "🔴 Нужно решение",
    "stop_requested": "🟠 Остановка",
    "local_writer": "🟡 Локальный CLI",
    "executing": "🟢 В работе",
    "preparing": "🟢 Запуск",
    "queued": "⏳ В очереди",
    "idle": "⚪ Свободно",
}


@dataclass(frozen=True, slots=True)
class PersonalWidgetSnapshot:
    topic_id: int
    thread_id: int
    topic_title: str
    state_label: str
    headline: Headline
    agent_line: str
    turns_count: int
    context_label: str
    context_percent: int | None
    quota_label: str
    quota_percent: int | None
    badges: tuple[str, ...]


def _clean_topic_title(raw_title: str, thread_id: int) -> str:
    title = " ".join(raw_title.split())
    if not title or title.casefold() in _GENERIC_TITLES or title == f"Topic {thread_id}":
        return "Основной чат" if thread_id == 1 else "Личный чат"
    return title[:72]


def _active_badges(
    config: HubConfig,
    agent: AgentDefinition,
    *,
    writer_mode: str,
) -> tuple[str, ...]:
    chips: list[str] = []
    if agent.runtime == "antigravity":
        has_acp = agent.acp_executable is not None and agent.acp_route_environment is not None
        chips.append("ACP Steer" if has_acp else "Очередь FIFO")
        if has_acp and agent.acp_questions:
            chips.append("Вопросы")
        chips.append("PDF·XLSX·IMG")
        chips.append("Sandbox")
    elif agent.runtime == "codex":
        chips.append("Steer")
        chips.append("/goal")
        profile = config.codex_permission_profile or "sandbox"
        chips.append("Full" if profile == "full" else "Sandbox")
    elif agent.runtime == "claude":
        chips.append("Поправки" if config.claude_stream_input else "Очередь FIFO")
        if config.claude_image_input:
            chips.append("Фото")
        perms = config.claude_file_permissions
        mode = perms.profile if perms is not None else None
        if isinstance(mode, str) and mode:
            chips.append(mode.title())
        else:
            chips.append("Текст")
    else:
        chips.append("Очередь FIFO")
    if config.session_handoff:
        chips.append("Handoff")
    if writer_mode != "telegram":
        chips.append("CLI /local")
    elif agent.terminal_enabled:
        chips.append("Telegram · /local")
    else:
        chips.append("Telegram")
    return tuple(chips)


def build_personal_widget_snapshot(
    config: HubConfig,
    state: HubState,
    *,
    topic_id: int,
    now: datetime,
) -> PersonalWidgetSnapshot:
    db = state._connection
    row = db.execute(
        "SELECT topic_id,chat_id,thread_id,title,active_agent_id FROM topics WHERE topic_id=?",
        (topic_id,),
    ).fetchone()
    if row is None:
        raise KeyError(f"unknown topic_id: {topic_id}")
    chat_id = int(row["chat_id"])
    thread_id = int(row["thread_id"])
    personal = for_chat(config, chat_id)
    if personal is None or row["active_agent_id"] not in (None, personal.agent_id):
        raise ValueError("personal card binding changed")
    agent_id = personal.agent_id
    agent = config.require_agent(agent_id)
    names = panel_agent_names(config.agents)
    panel = read_panel_snapshot(
        db,
        topic_id=topic_id,
        now=now,
        agent_names=names,
        include_sibling_writer=False,
    )
    active = state.active_session(topic_id)
    if active is not None and active.agent_id != agent_id:
        raise ValueError("personal session binding changed")
    session_id = active.session_id if active is not None else None
    model = active.model if active is not None else agent.default_model
    effort = active.effort if active is not None else agent.default_effort
    writer = active.writer_mode if active is not None else "telegram"
    ctx_pct: int | None = (
        round(active.context_remaining_percent)
        if active is not None and active.context_remaining_percent is not None
        else None
    )
    ctx_label = f"{ctx_pct}% свободно" if ctx_pct is not None else "н/д"
    quota_pct: int | None = None
    quota_label = "н/д"
    tz = ZoneInfo(PANEL_TIMEZONE)

    if agent.runtime in ("claude", "antigravity"):
        ctx_pct = None
        ctx_label = "н/д"
        if session_id is not None:
            reader = (
                ClaudeUsageStatus(state)
                if agent.runtime == "claude"
                else AntigravityUsageStatus(state)
            )
            usage = reader.last_usage(session_id)
            tokens = last_context_tokens(usage)
            if tokens is not None:
                ctx_label = f"{format_tokens(tokens)} (посл. запрос)"
                if estimate := remaining_context_estimate(usage):
                    ctx_pct = round(float(estimate.split("%", 1)[0]))
                    ctx_label = f"≈{ctx_pct}% свободно · {format_tokens(tokens)}"
    if agent.runtime == "antigravity":
        telemetry_cfg = config.provider_telemetry.get(agent.agent_id)
        if telemetry_cfg is not None:
            telemetry = load_antigravity_telemetry(
                telemetry_cfg,
                selected_model=model,
                selected_effort=effort,
            )
            if model == "provider-selected" and telemetry.model:
                model = telemetry.model
            if effort == "default" and telemetry.effort:
                effort = telemetry.effort
            if telemetry.quota_remaining is not None:
                quota_pct = int(telemetry.quota_remaining)
                quota_label = f"{quota_pct}%"
                if telemetry.quota_resets_at is not None:
                    reset_dt = datetime.fromtimestamp(telemetry.quota_resets_at, tz)
                    quota_label += f" ↻ {reset_dt:%d.%m %H:%M}"

    turns = 0
    if session_id is not None:
        turns = int(
            db.execute(
                """SELECT COUNT(*) FROM provider_jobs
                   WHERE topic_id=? AND session_id=? AND status IN ('result_ready','completed')""",
                (topic_id, session_id),
            ).fetchone()[0]
        )
    title = _clean_topic_title(str(row["title"] or ""), thread_id)
    state_label = _HEADLINE_RU[panel.headline]
    if "delivery_unknown" in panel.owner_reasons:
        state_label = "🔴 Доставка не подтверждена"
    elif "uncertain" in panel.owner_reasons:
        state_label = "🔴 Исход неизвестен"
    elif "approval" in panel.owner_reasons:
        state_label = "🔴 Нужно разрешение"
    elif panel.headline == "idle" and panel.last_result == "saved":
        state_label = "⏳ Ответ сохранён"
    if panel.queued:
        state_label += f" ({panel.queued})"
    model_short = model.replace("_", "-")
    agent_line = f"{agent.display_name} · {model_short} · {effort} · ходов: {turns}"
    badges = _active_badges(config, agent, writer_mode=writer)
    return PersonalWidgetSnapshot(
        topic_id=topic_id,
        thread_id=thread_id,
        topic_title=title,
        state_label=state_label,
        headline=panel.headline,
        agent_line=agent_line,
        turns_count=turns,
        context_label=ctx_label,
        context_percent=ctx_pct,
        quota_label=quota_label,
        quota_percent=quota_pct,
        badges=badges,
    )


def personal_widget_chat_data(snapshot: PersonalWidgetSnapshot) -> str:
    """Serialize compact Profile-1 chat_data strictly within 1024 UTF-8 bytes."""
    # Even a single control character can take six bytes in JSON. The last
    # profile has at most 120 such characters plus fixed keys and two percents.
    for title, status, model, label, chips in (
        (72, 64, 96, 48, 12),
        (24, 48, 72, 36, 4),
        (20, 24, 36, 20, 0),
    ):
        payload = {
            "t": snapshot.topic_title[:title],
            "s": snapshot.state_label[:status],
            "m": snapshot.agent_line[:model],
            "cl": snapshot.context_label[:label],
            "cp": snapshot.context_percent,
            "ql": snapshot.quota_label[:label],
            "qp": snapshot.quota_percent,
            "b": [b[:32] for b in snapshot.badges[:chips]],
        }
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(encoded.encode("utf-8")) <= 1024:
            return encoded
    raise ValueError("invalid personal widget values")


def personal_widget_caption(snapshot: PersonalWidgetSnapshot) -> str:
    return f"Пульс сессии · {snapshot.topic_title}"[:120]


def _ascii_bar(percent: int | None) -> str:
    if percent is None:
        return ""
    clamped = max(0, min(100, percent))
    filled = round(clamped / 10)
    return " " + ("▰" * filled) + ("▱" * (10 - filled))


def render_personal_widget_fallback_html(
    snapshot: PersonalWidgetSnapshot,
    *,
    prepared_at: datetime,
) -> str:
    """Render the phone-friendly HTML fallback card when sendWidget is disallowed."""
    tz = ZoneInfo(PANEL_TIMEZONE)
    stamp = prepared_at.astimezone(tz).strftime("%H:%M")
    title = html.escape(snapshot.topic_title, quote=False)
    status = html.escape(snapshot.state_label, quote=False)
    meta = html.escape(snapshot.agent_line, quote=False)
    ctx = html.escape(snapshot.context_label, quote=False) + _ascii_bar(snapshot.context_percent)
    quota = html.escape(snapshot.quota_label, quote=False) + _ascii_bar(snapshot.quota_percent)
    chips = " · ".join(f"<code>{html.escape(b, quote=False)}</code>" for b in snapshot.badges)
    return "\n".join(
        (
            f"<b>Пульс сессии · {title}</b>",
            f"{status} · обновлено {stamp} МСК",
            meta,
            f"Контекст: {ctx}",
            f"Лимиты: {quota}",
            chips,
        )
    )


def personal_widget_digest(chat_data: str, *, html_mode: bool) -> str:
    mode = "html:" if html_mode else "widget:"
    return hashlib.sha256((mode + chat_data).encode("utf-8")).hexdigest()


def try_handle_personal_widget_command(service: Any, message: TopicMessage) -> bool | None:
    """Handle `/widget`, `/widget pin` and `/widget off` inside personal bot chats."""
    personal: PersonalChat | None = getattr(service, "personal", None)
    if personal is None or message.chat_id != personal.chat_id:
        return None
    command = None if message.is_forwarded else parse_command(message.text)
    if command is None or command.name != "widget":
        return None
    address = message.text.split()[0].partition("@")[2]
    if address and address.casefold() != service.agent.telegram_username.casefold():
        return False
    if not service.state.claim_message(
        message.chat_id, message.message_id, observer_agent_id=personal.agent_id
    ):
        return False
    if message.sender_id != personal.owner_user_id:
        return False
    if (
        message.attachments
        or message.unavailable_materials
        or message.text_source != "text"
        or command.arguments not in ((), ("pin",), ("off",))
    ):
        service._send_text(message, PERSONAL_WIDGET_USAGE)
        return True
    topic = service._topic(message, personal.project_id)
    service._ensure_default_session(topic)
    store = TopicPanelStore(service.state)
    now = datetime.now(timezone.utc)
    if command.arguments == ("off",):
        closed = store.close(topic.topic_id, now=now)
        service._send_text(
            message,
            "Виджет «Пульс сессии» в этой теме остановлен."
            if closed
            else "В этой теме нет активного виджета «Пульс сессии».",
        )
        return True
    store.open(topic, now=now, pin=command.arguments == ("pin",))
    return True


def handle_personal_widget_callback(service: Any, callback: TopicCallback) -> bool:
    """Handle `pn:<instance>` refresh button on the personal widget HTML fallback card."""
    personal: PersonalChat | None = getattr(service, "personal", None)
    match = _REFRESH_RE.fullmatch(callback.data)
    if (
        personal is None
        or callback.chat_id != personal.chat_id
        or callback.sender_id != personal.owner_user_id
        or callback.message_sender_id != personal.bot_user_id
        or match is None
    ):
        service.telegram.answer_callback(
            callback.callback_id, "Карточка устарела; отправьте /widget"
        )
        return True
    outcome = TopicPanelStore(service.state).request_refresh(
        chat_id=callback.chat_id,
        thread_id=callback.thread_id,
        message_id=callback.message_id,
        instance=int(match.group(1)),
        now=datetime.now(timezone.utc),
    )
    service.telegram.answer_callback(
        callback.callback_id,
        "Карточка устарела; отправьте /widget"
        if outcome == "stale"
        else "Проверяю «Пульс сессии»…",
    )
    return True


class PersonalSessionWidgetSender(TopicPanelSender):
    """Low-priority sender for personal-chat topic widgets and HTML fallback cards."""

    def __init__(
        self,
        config: HubConfig,
        state: HubState,
        api: PanelTelegram,
        *,
        transport_success: Callable[[], None],
        transport_failure: Callable[[TelegramError], None],
        record_event: Callable[[str, str, str], None],
        chat_registered: Callable[[int, str], bool],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        self._state = state
        super().__init__(
            state,
            api,
            agent_names=panel_agent_names(config.agents),
            transport_success=transport_success,
            transport_failure=transport_failure,
            record_event=record_event,
            chat_registered=chat_registered,
            clock=clock,
        )

    def deliver_one(self, *, now: datetime | None = None) -> bool:
        current = now if now is not None else datetime.now(timezone.utc)
        recovered = self.store.recover_stale(now=current)
        if recovered:
            self._record_event("warning", "personal_widget_send_unknown", f"expired={recovered}")
        tick = self._clock() if now is None else now.timestamp()
        if tick < self._next_scan:
            return False
        self._next_scan = tick + PANEL_SCAN_SECONDS
        monotonic = self._clock()
        if self.store.paused(now=current):
            return False
        for panel in self.store.due(now=current, personal=True):
            personal = for_chat(self._config, panel.chat_id)
            if personal is None or panel.chat_id < PERSONAL_BASE:
                self.store.stop(panel, reason="project_unbound", now=current)
                continue
            try:
                self._connection.execute("BEGIN")
                try:
                    snap = build_personal_widget_snapshot(
                        self._config, self._state, topic_id=panel.topic_id, now=current
                    )
                finally:
                    self._connection.rollback()
                chat_data = personal_widget_chat_data(snap)
            except Exception as error:
                survived("personal_widget_sender.snapshot", error)
                self.store.postpone(
                    panel, next_due_at=current + timedelta(seconds=PANEL_IDLE_SECONDS), now=current
                )
                continue
            html_mode = self.store.html_fallback(panel)
            digest = personal_widget_digest(
                render_personal_widget_fallback_html(
                    snap, prepared_at=datetime.fromtimestamp(0, timezone.utc)
                )
                if html_mode
                else chat_data,
                html_mode=html_mode,
            )
            next_due = current + timedelta(
                seconds=(
                    PANEL_IDLE_SECONDS
                    if snap.headline in ("idle", "local_writer")
                    else PANEL_ACTIVE_SECONDS
                )
            )
            if not self._chat_registered(panel.chat_id, panel.project_id):
                self.store.stop(panel, reason="project_unbound", now=current)
                self._record_event("warning", "personal_widget_unbound", "widget stopped")
                continue
            if panel.message_id is not None and digest == panel.confirmed_digest:
                self.store.defer_unchanged(panel, next_due_at=next_due, now=current)
                continue
            if html_mode:
                payload_html = render_personal_widget_fallback_html(snap, prepared_at=current)
                markup: dict[str, Any] = panel_keyboard(panel.instance)
            else:
                payload_html = PERSONAL_WIDGET_HTML
                markup = {
                    "mode": "widget",
                    "chat_data": chat_data,
                    "caption": personal_widget_caption(snap),
                }
            operation = self.store.begin(
                panel,
                payload_html=payload_html,
                reply_markup=markup,
                body_digest=digest,
                now=current,
            )
            if operation is None:
                continue
            self._send_personal(
                operation,
                personal=personal,
                html_mode=html_mode,
                next_due=next_due,
                now=current,
                cycle_started=monotonic,
            )
            return True
        return False

    def _send_personal(
        self,
        operation: PanelOperation,
        *,
        personal: PersonalChat,
        html_mode: bool,
        next_due: datetime,
        now: datetime,
        cycle_started: float,
    ) -> None:
        try:
            if html_mode:
                message_id = self._send_html_card(operation, personal)
            else:
                message_id = self._send_native_widget(operation, personal)
        except TelegramError as error:
            settled = self._settled_at(now, cycle_started)
            if (
                not html_mode
                and operation.kind == "create"
                and error.failure_class == "api_rejection"
                and error.widget_not_allowed
            ):
                self.store.reject(
                    operation,
                    error_code="widget_not_allowed",
                    now=settled,
                    retry_at=settled,
                )
                self._record_event(
                    "info", "personal_widget_html_fallback", f"agent={personal.agent_id}"
                )
                return
            self._settle_error(operation, error, next_due=next_due, now=settled)
            return
        except Exception as error:
            survived("personal_widget_sender.send", error)
            self.store.mark_unknown(
                operation,
                error_code="unexpected_client",
                now=self._settled_at(now, cycle_started),
            )
            self._record_event("warning", "personal_widget_send_unknown", f"kind={operation.kind}")
            return
        self.store.confirm(
            operation,
            receipt_message_id=message_id,
            next_due_at=next_due,
            now=self._settled_at(now, cycle_started),
        )
        self._transport_success()
        if self.store.claim_pin(operation, message_id, now=self._settled_at(now, cycle_started)):
            try:
                pinned = self._api.call(
                    "pinChatMessage",
                    chat_id=operation.chat_id,
                    message_id=message_id,
                    disable_notification="true",
                )
                if pinned is not True:
                    raise TelegramError("pin receipt missing", failure_class="invalid_response")
                self._record_event("info", "personal_widget_pinned", "pin confirmed")
            except Exception as pin_error:
                self._record_event("warning", "personal_widget_pin_unconfirmed", "pin not retried")
                survived("personal_widget_sender.pin", pin_error)

    @staticmethod
    def _receipt(receipt: object, operation: PanelOperation, personal: PersonalChat) -> int:
        if isinstance(receipt, dict):
            sender = receipt.get("from")
            chat = receipt.get("chat")
            mid = receipt.get("message_id")
            thread = receipt.get("message_thread_id", 1)
            if (
                isinstance(sender, dict)
                and type(sender.get("id")) is int
                and sender["id"] == personal.bot_user_id
                and sender.get("is_bot") is True
                and isinstance(chat, dict)
                and type(chat.get("id")) is int
                and chat["id"] == personal.owner_user_id
                and chat.get("type") == "private"
                and type(mid) is int
                and mid > 0
                and type(thread) is int
                and thread == operation.thread_id
                and (operation.kind == "create" or mid == operation.target_message_id)
            ):
                return mid
        raise TelegramError(
            "invalid private card receipt", operation="api_call", failure_class="invalid_response"
        )

    def _send_html_card(self, operation: PanelOperation, personal: PersonalChat) -> int:
        params: dict[str, object] = dict(
            chat_id=operation.chat_id,
            text=operation.payload_html,
            parse_mode="HTML",
            disable_web_page_preview="true",
            reply_markup=json.dumps(operation.reply_markup, ensure_ascii=False),
        )
        if operation.kind == "create":
            if operation.thread_id != 1:
                params["message_thread_id"] = operation.thread_id
            receipt = self._api.call(
                "sendMessage", **params, disable_notification="true", protect_content="true"
            )
        else:
            receipt = self._api.call(
                "editMessageText", **params, message_id=operation.target_message_id
            )
        return self._receipt(receipt, operation, personal)

    def _send_native_widget(self, operation: PanelOperation, personal: PersonalChat) -> int:
        chat_data = str(operation.reply_markup.get("chat_data") or "{}")
        caption = str(operation.reply_markup.get("caption") or "")
        if operation.kind == "create":
            params: dict[str, object] = {
                "chat_id": operation.chat_id,
                "html": operation.payload_html,
                "chat_data": chat_data,
                "caption": caption,
                "protect_content": "true",
                "disable_notification": "true",
            }
            if operation.thread_id != 1:
                params["message_thread_id"] = operation.thread_id
            receipt = self._api.call("sendWidget", **params)
            return self._receipt(receipt, operation, personal)
        target = operation.target_message_id
        if target is None:
            raise ValueError("missing personal widget target message")
        receipt = self._api.call(
            "editMessageWidgetData",
            chat_id=operation.chat_id,
            message_id=target,
            chat_data=chat_data,
        )
        if receipt is not True:
            raise TelegramError(
                "editMessageWidgetData returned an invalid receipt",
                operation="api_call",
                failure_class="invalid_response",
            )
        return target
