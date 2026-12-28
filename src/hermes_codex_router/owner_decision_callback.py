"""Controller handling of owner decision buttons on Hub-bot messages.

``bh:`` confirms or cancels one held request. ``ud:`` decides one uncertain
non-Codex job (ADR 0107). ``ml:`` passes one agent letter to its topic's agent
(ADR 0112). All run before the generic callback claim: each press is bound to
its delivered message and a repeated press returns the outcome already taken,
without new effects.
"""

from __future__ import annotations

from typing import Any

from . import claude_retry
from .agent_letter_callback import handle_letter_process
from .agent_mail import LETTER_CALLBACK_PREFIX
from .decision_cards import deliver_card
from .diagnostic_log import survived
from .state import StateError
from .telegram import TelegramError, TopicCallback
from .topic_execution import resolve_topic_execution_root
from .uncertain_decision import DONE_CALLBACK, parse_callback
from .uncertain_decision_state import UncertainDecision, UncertainDecisionState

OWNER_DECISION_PREFIXES = ("bh:", "ud:", LETTER_CALLBACK_PREFIX, claude_retry.PREFIX)


def handle_owner_decision_callback(service: Any, callback: TopicCallback) -> bool:
    if callback.sender_id not in service.config.owner_user_ids:
        service.telegram.answer_callback(
            callback.callback_id,
            "Только владелец может решить судьбу запроса"
            if callback.data.startswith("bh:")
            else "Только владелец может передать письмо агенту"
            if callback.data.startswith(LETTER_CALLBACK_PREFIX)
            else "Только владелец может решить судьбу задачи",
        )
        return True
    if callback.data.startswith(claude_retry.PREFIX):
        return _retry_claude(service, callback)
    if callback.data.startswith(LETTER_CALLBACK_PREFIX):
        return handle_letter_process(service, callback)
    if callback.data.startswith("bh:"):
        return _held(service, callback)
    return _uncertain(service, callback)


def _retry_claude(service: Any, callback: TopicCallback) -> bool:
    from .preexecution_retry_state import PreexecutionRetryState
    from .topic_execution import ExecutionRootError

    bot = service.config.hub_bot
    if (
        service.ingress_identity != "hub"
        or bot is None
        or not bot.telegram_user_id
        or callback.message_sender_id != bot.telegram_user_id
        or callback.chat_id >= 0
    ):
        _answer(service, callback, "Кнопка недоступна")
        return True
    source = callback.data.removeprefix(claude_retry.PREFIX)
    try:
        job = service.state.get_provider_job(source)
        topic = service.state.get_topic(job.topic_id)
        if (topic.chat_id, topic.thread_id) != (callback.chat_id, callback.thread_id):
            raise StateError("wrong retry topic")
        root = resolve_topic_execution_root(service.state, service.registry, topic)
        _, created = PreexecutionRetryState(service.state).retry_from_notice(
            source_job_id=source,
            chat_id=callback.chat_id,
            thread_id=callback.thread_id,
            notice_message_id=callback.message_id,
            reply_message_id=callback.message_id,
            canonical_root=root,
            model_provider=None,
            provider_runtime=service.config.require_agent(job.agent_id).runtime,
            telegram_ingress_identity="hub",
            claude_config=service.config,
        )
    except (StateError, KeyError, ValueError, OSError, ExecutionRootError):
        _answer(service, callback, "Повтор недоступен. Проверьте сессию и очередь в /status.")
        return True
    _answer(service, callback, "Задание поставлено в очередь" if created else "Повтор уже принят")
    try:
        service.telegram.call(
            "editMessageReplyMarkup",
            chat_id=callback.chat_id,
            message_id=callback.message_id,
            reply_markup='{"inline_keyboard":[]}',
        )
    except TelegramError as error:
        survived("claude_retry.markup", error)
    return True


def _held(service: Any, callback: TopicCallback) -> bool:
    try:
        _, action, job_id = callback.data.split(":", 2)
        if action not in {"c", "x"}:
            raise StateError("unknown held-job decision")
        decision = service.state.decide_held_provider_job(
            job_id=job_id,
            action="confirm" if action == "c" else "cancel",
            chat_id=callback.chat_id,
            thread_id=callback.thread_id,
            notice_message_id=callback.message_id,
        )
    except (ValueError, StateError):
        _answer(service, callback, "Действие недоступно. Проверьте состояние запроса на карточке.")
        deliver_card(service.state, service.telegram, callback=callback)
        return True
    _answer(
        service,
        callback,
        "Запуск подтверждён; запрос ожидает своей очереди"
        if decision == "confirmed"
        else "Запрос отменён",
    )
    deliver_card(service.state, service.telegram, callback=callback)
    return True


def _uncertain(service: Any, callback: TopicCallback) -> bool:
    if callback.data == DONE_CALLBACK:
        _answer(service, callback, "Решение уже принято")
        return True
    parsed = parse_callback(callback.data)
    hub_bot = service.config.hub_bot
    hub_bot_id = hub_bot.telegram_user_id if hub_bot is not None else None
    if (
        parsed is None
        or not service.config.hub_uncertain_decision_enabled
        or callback.message_sender_id is None
        or callback.message_sender_id != hub_bot_id
    ):
        _answer(service, callback, "Кнопка недоступна")
        return True
    action, snapshot = parsed
    try:
        project = service.config.project_for_chat(callback.chat_id)
        topic = service.state.find_topic(callback.chat_id, callback.thread_id)
        if topic is None or topic.project_id != project.project_id:
            raise ValueError("topic binding changed")
        root = resolve_topic_execution_root(service.state, service.registry, topic)
        decision = UncertainDecisionState(service.state).decide(
            action=action,
            snapshot=snapshot,
            actor_user_id=callback.sender_id,
            callback_id=callback.callback_id,
            chat_id=callback.chat_id,
            thread_id=callback.thread_id,
            prompt_message_id=callback.message_id,
            canonical_root=root,
        )
    except StateError as exc:
        _answer(service, callback, str(exc)[:180])
        deliver_card(
            service.state,
            service.telegram,
            callback=callback,
            refusal=getattr(exc, "card_reason", None),
        )
        return True
    except (KeyError, ValueError, OSError):
        _answer(service, callback, "Не удалось проверить рабочую папку. Решение не принято.")
        deliver_card(service.state, service.telegram, callback=callback, refusal="binding")
        return True
    _answer(service, callback, _outcome(decision))
    deliver_card(service.state, service.telegram, callback=callback)
    return True


def _outcome(decision: UncertainDecision) -> str:
    if not decision.created:
        return (
            "Решение уже принято: проверка и продолжение"
            if decision.action == "continue"
            else "Решение уже принято: закрыто без повтора"
        )
    if decision.action == "close":
        return "Закрыто без повтора; пауза от этой задачи снята"
    held = f"; запросов на паузе: {decision.held_count}" if decision.held_count else ""
    return "Проверка и продолжение поставлены в очередь" + held


def _answer(service: Any, callback: TopicCallback, text: str) -> None:
    # An expired query ("query is too old") must not fail the press handling.
    try:
        service.telegram.answer_callback(callback.callback_id, text)
    except TelegramError as error:
        survived("uncertain_decision.markup", error)
