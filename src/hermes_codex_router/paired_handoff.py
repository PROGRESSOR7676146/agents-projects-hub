"""Two-agent handoff: frozen, non-authoritative display and callback codecs (ADR 0114)."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass

from .session_handoff import NEW_SESSION_LABEL

BRIDGE_NOTICE = (
    "Парная передача временно недоступна: версия для отката может не поддерживать её. "
    "Новая сессия не создана."
)
CLOSE_PREFIX = "handoff-close:"
CONFIRMED = "Завершение подтверждаю."
CLOSE_REQUEST = (
    "Владелец выбрал другого основного агента для продолжения. Заверши только свою текущую "
    "сессию по правилам проекта: сохрани важные результаты, решения, незавершённые задачи и "
    "открытые проверки; обнови документацию и запись для следующей сессии, где нужно. "
    "Убери только свои ненужные временные ресурсы. Не удаляй чужую или несохранённую работу "
    "и данные, не меняй службы и полномочия, не отвечай на запросы разрешений за владельца. "
    "Не начинай продолжение. Кратко сообщи, что сохранено, убрано и что осталось. Не добавляй "
    "кнопки, письмо или маркер handoff. Только если завершение полностью удалось, закончи "
    f"отчёт отдельной строкой без оформления: {CONFIRMED} При отказе, ошибке или сомнении "
    "объясни причину без этой строки: новая сессия не будет запущена."
)
ACTION = re.compile(r"ho:p:([0-9a-f]{24}):([01]):([p0-6])")


def name(agent: str) -> str:
    return {"codex": "Codex", "claude": "Claude"}.get(agent, agent)


@dataclass(frozen=True)
class Pair:
    token: str
    primary: str
    author: str
    options: bool

    def parties(self, side: int) -> tuple[str, str]:
        return (self.author, self.primary) if side else (self.primary, self.author)

    def keyboard(self, side: int | None = None, labels: tuple[str, ...] = ()) -> dict[str, object]:
        buttons = []
        if side is None:
            for i, role in enumerate(("оставить основным", "сделать основным")):
                agent, _ = self.parties(i)
                buttons.append((f"{name(agent)} · {role}", f"{i}:{'p' if self.options else '0'}"))
        else:
            buttons.append((NEW_SESSION_LABEL, f"{side}:0"))
            buttons.extend((f"▶ {label}", f"{side}:{i}") for i, label in enumerate(labels, 1))
        return {
            "inline_keyboard": [
                [{"text": label, "callback_data": f"ho:p:{self.token}:{action}"}]
                for label, action in buttons
            ]
        }

    def question(self) -> str:
        return (
            f"Резюме от {name(self.author)}. Сейчас основной — {name(self.primary)}.\n"
            "Кто станет основным и получит резюме в новой сессии? Второй агент сначала "
            "завершит работу по правилам проекта и отчитается."
            + (" Сначала выберите агента, затем задачу." if self.options else "")
        )


def snapshot(
    db: sqlite3.Connection, job_id: str, options: bool, closing: str | None = None
) -> Pair | None:
    """Bind both generations, routing epoch, selections, root and saved source, not titles."""
    row = db.execute(
        """SELECT a.agent_id,s.agent_id,t.project_id,t.chat_id,t.thread_id,t.execution_scope,
        t.topic_id,j.job_id,j.topic_sequence,r.visible_response,
        CASE WHEN c.session_id=a.session_id THEN c.provider_session_id ELSE a.provider_session_id END,
        CASE WHEN c.session_id=s.session_id THEN c.provider_session_id ELSE s.provider_session_id END,
        a.session_id,a.generation,a.model,a.effort,a.codex_permission_profile,
        s.session_id,s.generation,s.model,s.effort,s.codex_permission_profile,
        (SELECT integer_value FROM runtime_checkpoints WHERE checkpoint_key='pair-epoch:'||t.topic_id)
        FROM provider_jobs j JOIN provider_job_results r USING(job_id)
        JOIN topics t ON t.topic_id=j.topic_id JOIN agent_sessions s ON s.session_id=j.session_id
        JOIN agent_sessions a ON a.topic_id=t.topic_id AND a.status='active'
        LEFT JOIN provider_jobs c ON c.job_id=?
        WHERE j.job_id=? AND s.topic_id=t.topic_id AND s.status='satellite'
        AND s.agent_id=j.agent_id AND s.generation=j.session_generation AND a.agent_id=t.active_agent_id
        AND a.agent_id<>s.agent_id""",
        (closing, job_id),
    ).fetchone()
    if row is None:
        return None
    token = hashlib.sha256(json.dumps(tuple(row)).encode()).hexdigest()[:24]
    return Pair(token, row[0], row[1], options)
