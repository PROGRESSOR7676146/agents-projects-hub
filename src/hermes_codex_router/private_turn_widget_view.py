"""Read-only current-turn projection for one owner-selected project and group.

The caller owns a single read transaction. Only the first positively delivered
text part can supply a result preview. Prompts, native transcripts, errors and
file names never supply display text.
"""

from __future__ import annotations

import html
import json
import re
import sqlite3
from collections.abc import Mapping
from datetime import datetime
from zoneinfo import ZoneInfo

from .delivery_control_predicates import final_control_reconciled
from .delivery_hold_predicates import nonblocking_execution_notice, outbox_delivery_hold_released
from .root_blockers import _topic_link, persistent_root_blocker
from .task_activity_binding import activity_notice_is_current
from .topic_panel_snapshot import read_panel_snapshot
from .topic_panel_view import PANEL_TIMEZONE, PanelSnapshot
from .uncertain_decision import parse_prompt_part

WIDGET_CAPTION = "Текущий ход проекта · статус и результат"
WIDGET_HTML = """<style>button:disabled { display: none; }</style>
<h3 id="project"></h3><strong id="status"></strong>
<p id="detail"></p><p id="time"></p><button id="action"></button>
<script>
const widget = window.TelegramWidget;
const element = id => document.getElementById(id);
function draw() {
  const card = JSON.parse(widget.chatData);
  for (const id of ['project', 'status', 'detail', 'time']) {
    element(id).textContent = card[id];
  }
  const action = element('action');
  action.textContent = card.label;
  action.style.display = card.url ? 'inline-block' : 'none';
  action.onclick = () => { if (card.url) widget.openTelegramLink(card.url); };
}
widget.onEvent('chatDataChanged', draw);
draw();
</script>"""

_STATUS = {
    "needs_owner": "Нужно решение владельца",
    "stop_requested": "Запрошена остановка",
    "local_writer": "Работа в локальном терминале",
    "executing": "Агент работает",
    "preparing": "Ход запускается",
    "queued": "В очереди",
    "idle": "Активного хода нет",
}
_PRIORITY = tuple(_STATUS)
_UNKNOWN_HOLD = (
    f"o.status='unknown' AND NOT ({outbox_delivery_hold_released('o')} "
    f"OR {final_control_reconciled('o')} OR {nonblocking_execution_notice('o')})"
)
_SENSITIVE = re.compile(
    r"ключ|парол|секрет|учётн|учетн|токен|код доступ|адрес почт|"
    r"password|passphrase|secret|credential|token|api[ -]?key|private key|"
    r"bearer|login|authenticat|recovery (?:phrase|code)|seed phrase|pin[ -]?code",
    re.IGNORECASE,
)


def _preview(text: str) -> str:
    # Keep a complete short prose sentence. Formatting, paths, host names,
    # identifiers, long digit strings and credential vocabulary fall back to
    # a receipt-only caption. Never search later lines for something to quote.
    first = text.strip().splitlines()[0] if text.strip() else ""
    first = html.unescape(re.sub(r"</?(?:b|strong|i|em)>", "", first))
    sentence = re.split(r"(?<=[.!?])\s+", first, maxsplit=1)[0].strip()
    if not 8 <= len(sentence) <= 120 or _SENSITIVE.search(first):
        return ""
    if not re.fullmatch(r"[A-Za-zА-Яа-яЁё0-9 ,«»()—–-]+[.!?]?", sentence):
        return ""
    words = re.findall(r"[\w]+", sentence)
    if len(words) < 2 or any(
        len(word) > 24 or re.search(r"\d{4}|\d.*[^\d]|[^\d].*\d", word) for word in words
    ):
        return ""
    return sentence


def _time(label: str, timestamp: datetime | str | None) -> str:
    if isinstance(timestamp, str):
        timestamp = datetime.fromisoformat(timestamp)
    if timestamp is None or timestamp.tzinfo is None:
        return ""
    return f"{label} · {timestamp.astimezone(ZoneInfo(PANEL_TIMEZONE)):%d.%m %H:%M} МСК"


def _selected_topic(
    connection: sqlite3.Connection,
    project_id: str,
    chat_id: int,
    agent_names: Mapping[str, str],
    now: datetime,
) -> tuple[sqlite3.Row, PanelSnapshot] | None:
    # Read the last job per topic via its sequence index. Historical-only topics
    # cannot outrank the newest history, so skip their detailed evidence reads.
    topics = connection.execute(
        """SELECT t.topic_id,t.thread_id,j.job_id,j.status,j.created_at,j.updated_at,j.agent_id,
                  EXISTS (SELECT 1 FROM provider_jobs a WHERE a.topic_id=t.topic_id
                          AND a.status IN ('queued','leased','executing','retry_wait',
                                           'result_ready','indeterminate'))
                  OR EXISTS (SELECT 1 FROM provider_stop_requests s
                             WHERE s.topic_id=t.topic_id AND s.status='pending')
                  OR EXISTS (SELECT 1 FROM agent_sessions s WHERE s.topic_id=t.topic_id
                             AND s.status IN ('active','satellite')
                             AND s.writer_mode IN ('local','terminal'))
                  OR EXISTS (SELECT 1 FROM provider_jobs a JOIN telegram_outbox o USING(job_id)
                             WHERE a.topic_id=t.topic_id AND o.status='unknown') AS may_be_active
           FROM topics t LEFT JOIN provider_jobs j ON j.job_id=(
               SELECT x.job_id FROM provider_jobs x WHERE x.topic_id=t.topic_id
               ORDER BY x.topic_sequence DESC LIMIT 1)
           WHERE t.project_id=? AND t.chat_id=?
           ORDER BY MAX(j.updated_at, COALESCE((
               SELECT MAX(o.delivered_at) FROM telegram_outbox o WHERE o.job_id=j.job_id
               AND o.purpose='provider_result' AND o.status='delivered'
           ), j.updated_at)) DESC, j.created_at DESC, t.topic_id DESC""",
        (project_id, chat_id),
    )
    selected = None
    best = len(_PRIORITY)
    for topic in topics:
        if selected is not None and not topic["may_be_active"]:
            continue
        snapshot = read_panel_snapshot(
            connection,
            topic_id=topic["topic_id"],
            agent_names=agent_names,
            now=now,
            include_sibling_writer=False,
        )
        priority = _PRIORITY.index(
            "queued" if snapshot.headline == "idle" and snapshot.held else snapshot.headline
        )
        if priority < best:
            selected = topic, snapshot
            best = priority
            if priority == 0:
                break
    return selected


def _owner_state(
    db: sqlite3.Connection,
    topic_id: int,
    chat_id: int,
    thread_id: int,
    snapshot: PanelSnapshot,
) -> tuple[str, str, str, int | None]:
    if "uncertain" in snapshot.owner_reasons:
        blocker = persistent_root_blocker(db, topic_id=topic_id)
        assert blocker is not None and blocker.cause_job_id is not None
        row = db.execute(
            """SELECT j.updated_at,p.telegram_message_id,p.telegram_html
               FROM provider_jobs j LEFT JOIN telegram_outbox o ON o.job_id=j.job_id
                 AND o.purpose='execution_notice' AND o.chat_id=? AND o.thread_id=?
                 AND o.status='delivered'
               LEFT JOIN telegram_outbox_parts p ON p.outbox_id=o.outbox_id
                 AND p.part_index=(SELECT MAX(part_index) FROM telegram_outbox_parts
                                   WHERE outbox_id=o.outbox_id)
                 AND p.part_type='text' AND p.receipt_validation_version=1
                 AND p.delivered_at IS NOT NULL WHERE j.job_id=?""",
            (chat_id, thread_id, blocker.cause_job_id),
        ).fetchone()
        return (
            "Исход не подтверждён",
            "Нужно решение владельца",
            _time("Последнее изменение", row["updated_at"]),
            row["telegram_message_id"] if parse_prompt_part(row["telegram_html"] or "") else None,
        )
    if "delivery_unknown" in snapshot.owner_reasons:
        row = db.execute(
            f"""SELECT o.updated_at,n.telegram_message_id FROM telegram_outbox o
                JOIN provider_jobs j USING(job_id) LEFT JOIN task_lifecycle_notices n
                  ON n.event_key='delivery-wait:' || o.outbox_id AND n.job_id=j.job_id
                     AND n.chat_id=o.chat_id AND n.thread_id=o.thread_id
                     AND n.status='delivered' AND n.kind='delivery_wait'
                WHERE j.topic_id=? AND o.chat_id=? AND o.thread_id=? AND {_UNKNOWN_HOLD}
                ORDER BY o.updated_at DESC LIMIT 1""",
            (topic_id, chat_id, thread_id),
        ).fetchone()
        return (
            "Доставка не подтверждена",
            "Тема ждёт решения",
            _time("Последнее изменение", row["updated_at"]) if row else "",
            row["telegram_message_id"] if row else None,
        )
    row = db.execute(
        """SELECT n.telegram_message_id,n.job_id,n.event_key,n.created_at
           FROM task_lifecycle_notices n JOIN provider_jobs j
             USING(job_id) WHERE n.kind='approval_wait' AND n.status='delivered'
             AND n.chat_id=? AND n.thread_id=? AND j.topic_id=? AND j.status='executing'
             ORDER BY n.updated_at DESC LIMIT 1""",
        (chat_id, thread_id, topic_id),
    ).fetchone()
    current_notice = row is not None and activity_notice_is_current(
        db,
        job_id=row["job_id"],
        kind="approval_wait",
        event_key=row["event_key"],
        chat_id=chat_id,
        thread_id=thread_id,
        created_at=row["created_at"],
        timestamp=snapshot.observed_at.isoformat(),
    )
    status = "Агент ждёт разрешения"
    if "user_input" in snapshot.owner_reasons:
        status = "Агент ждёт вашего ответа в Codex"
        if "approval" in snapshot.owner_reasons:
            status += " и разрешения"
    return (
        status,
        "Нужно решение владельца",
        _activity_time(snapshot),
        row["telegram_message_id"] if row is not None and current_notice else None,
    )


def _activity_time(snapshot: PanelSnapshot) -> str:
    events = (
        ("Активность агента", snapshot.activity_at),
        ("Промежуточное сообщение доставлено", snapshot.interim_delivered_at),
        ("Начало хода", snapshot.started_at),
    )
    observed = [(label, stamp) for label, stamp in events if stamp is not None]
    return _time(*max(observed, key=lambda item: item[1])) if observed else ""


def _idle_state(
    db: sqlite3.Connection,
    topic: sqlite3.Row,
    chat_id: int,
    agent_names: Mapping[str, str],
) -> tuple[str, str, str, int | None]:
    final = db.execute(
        """SELECT o.status,o.telegram_message_id,o.delivered_at,p.telegram_message_id AS first_id,
                  substr(p.telegram_html,1,480) AS first_text,
                  (SELECT COUNT(*) FROM telegram_outbox_parts f WHERE f.outbox_id=o.outbox_id
                    AND f.part_type='document' AND f.telegram_message_id IS NOT NULL
                    AND f.delivered_at IS NOT NULL AND f.receipt_validation_version=1) AS files
           FROM telegram_outbox o LEFT JOIN telegram_outbox_parts p ON p.outbox_id=o.outbox_id
             AND p.part_index=1 AND p.part_type='text' AND p.telegram_message_id IS NOT NULL
             AND p.delivered_at IS NOT NULL AND p.receipt_validation_version=1
           WHERE o.job_id=? AND o.purpose='provider_result' AND o.chat_id=? AND o.thread_id=?""",
        (topic["job_id"], chat_id, topic["thread_id"]),
    ).fetchone()
    agent = agent_names.get(topic["agent_id"], topic["agent_id"]) or ""
    if final and final["status"] == "delivered" and final["delivered_at"]:
        detail = _preview(final["first_text"] or "") or agent
        if final["files"]:
            detail = f"{detail} · Файлов: {final['files']}".strip(" ·")
        return (
            "Ответ доставлен",
            detail,
            _time("Доставлено", final["delivered_at"]),
            final["first_id"] or final["telegram_message_id"],
        )
    status = {
        "indeterminate": "Исход не подтверждён",
        "cancelled": "Ход отменён",
        "failed": "Ход завершился с ошибкой",
        "result_ready": "Ответ сохранён, доставка не подтверждена",
        "completed": "Ход завершён",
    }.get(topic["status"], _STATUS["idle"])
    return status, agent, _time("Последнее изменение", topic["updated_at"]), None


def private_widget_data(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    chat_id: int,
    agent_names: Mapping[str, str],
    now: datetime,
) -> str:
    """Return Telegram chat_data (at most 1024 UTF-8 bytes) for this project."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("widget observation time must be timezone-aware")
    selected = _selected_topic(connection, project_id, chat_id, agent_names, now)
    card = {
        "project": project_id[:64],
        "status": _STATUS["idle"],
        "detail": "",
        "time": "",
        "label": "",
        "url": "",
    }
    if selected:
        topic, snapshot = selected
        url = _topic_link(chat_id, topic["thread_id"]) or ""
        label = "Открыть тему"
        target = None
        if snapshot.headline == "needs_owner":
            status, detail, stamp, target = _owner_state(
                connection, topic["topic_id"], chat_id, topic["thread_id"], snapshot
            )
            if target:
                label = "К запросу"
        elif snapshot.headline == "idle" and snapshot.held:
            status, detail, stamp = "Запрос на паузе", f"Удержано: {snapshot.held}", ""
        elif snapshot.headline == "idle":
            status, detail, stamp, target = _idle_state(connection, topic, chat_id, agent_names)
            if target:
                label = "Открыть результат"
        else:
            status = _STATUS[snapshot.headline]
            detail = snapshot.agent or ""
            stamp = _activity_time(snapshot)
        if target and url:
            url = f"{url}/{target}"
        card.update(
            status=status, detail=detail[:180], time=stamp, url=url, label=label if url else ""
        )
    # Installed identities and multibyte scripts may exceed Telegram's byte
    # budget. Trim optional display fields, never the action's destination.
    for field in ("detail", "project"):
        encoded = json.dumps(card, ensure_ascii=False, separators=(",", ":"))
        excess = len(encoded.encode()) - 1024
        if excess <= 0:
            return encoded
        text = card[field].encode()
        card[field] = text[: max(0, len(text) - excess)].decode(errors="ignore")
    return json.dumps(card, ensure_ascii=False, separators=(",", ":"))


def private_widget_rejection_notice(status: int | None, widget_not_allowed: bool) -> str:
    """Plain owner copy for a card that Telegram refused (ADR 0106 shape)."""
    if widget_not_allowed:
        text = (
            "⛔ Карточка «Текущий ход» не появилась: Telegram сейчас не разрешает ботам "
            "отправлять виджеты. Hub остановил карточку и больше не пытается.\n"
            "Попробовать снова позже — /widget."
        )
    else:
        code = f" (HTTP {status})" if status is not None else ""
        text = (
            f"⛔ Карточка «Текущий ход» остановлена: Telegram отклонил запрос{code}. "
            "Hub больше не пытается.\nВключить снова — /widget."
        )
    return text


def private_widget_caption(data: str) -> str:
    """Readable fallback on clients without widgets, also used by pin previews."""
    card = json.loads(data)
    return "\n".join(
        part for part in (f"{card['project']} · {card['status']}", card["detail"]) if part
    )
