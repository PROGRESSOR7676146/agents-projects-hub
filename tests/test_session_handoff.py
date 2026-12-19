"""One-tap new session with the previous answer as handoff (ADR 0114); fictional Telegram."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast
from unittest import mock

from hermes_codex_router.controller_admission import (
    CommittedAdmission,
    DurableAdmissionFailure,
    DurableAdmissionRequest,
    RejectedAdmission,
    controller_provider_admission,
)
from hermes_codex_router.custom_choice_wait import cancel_wait, open_wait, pending_card
from hermes_codex_router.final_delivery import deliver_final_part
from hermes_codex_router.hub_config import (
    AgentDefinition,
    HubConfig,
    HubTelegramBot,
    ProjectBinding,
    TerminalSettings,
)
from hermes_codex_router.incoming_materials import IncomingMaterialDraft
from hermes_codex_router.metadata import format_agent_response
from hermes_codex_router.models import Project, ProjectRegistry
from hermes_codex_router.provider_catalog_cache import CachedProviderModel, CatalogSnapshot
from hermes_codex_router.reply_choices import CUSTOM_CHOICE_LABEL
from hermes_codex_router.service import ProjectHubService
from hermes_codex_router.session_handoff import (
    HANDOFF_PART_MARKER,
    HANDOFF_PROMPT_HTML,
    MAX_HANDOFF_CHARACTERS,
    NEW_SESSION_LABEL,
    TOO_LONG_NOTICE_HTML,
    append_handoff_suffix,
    extract_handoff,
    fits,
    handoff_binding,
    handoff_part_html,
    keyboard,
    parse_handoff_callback,
    parse_handoff_part,
    project_setting,
    request_text,
    split_handoff_suffix,
    turn_note,
    variant_request_text,
)
from hermes_codex_router.session_handoff_callback import (
    LOCAL_WRITER,
    VARIANT_NEEDS_TEXT,
    VARIANT_PROMPT,
    VARIANT_PROMPT_HTML,
    WORK_RUNNING,
    handle_custom_variant,
)
from hermes_codex_router.state import HubState, SessionRecord, StateError
from hermes_codex_router.state_handoff import HandoffAdmission
from hermes_codex_router.telegram import TelegramError, TopicMessage, parse_topic_callback
from tests.git_fixtures import init_git_root
from tests.test_service_integration import persist_registry

CHAT = -1001234567890
THREAD = 77
HUB_BOT_ID = 9001
ANSWER = "Готово: PR смержен.\nДальше релиз, потом кнопка."


class GrammarTests(unittest.TestCase):
    def test_plain_marker_is_removed_and_has_no_options(self) -> None:
        self.assertEqual(extract_handoff(f"{ANSWER}\n[[handoff]]"), (ANSWER, ()))

    def test_options_case_and_spacing(self) -> None:
        self.assertEqual(
            extract_handoff(f"{ANSWER}\n  [[ HANDOFF : Релиз |  Кнопка ]]  \n"),
            (ANSWER, ("1. Релиз", "2. Кнопка", CUSTOM_CHOICE_LABEL)),
        )
        self.assertEqual(
            extract_handoff(f"{ANSWER}\n[[handoff: Релиз]]"),
            (ANSWER, ("1. Релиз", CUSTOM_CHOICE_LABEL)),
        )

    def test_invalid_markers_leave_the_text_alone(self) -> None:
        for text in (
            ANSWER,
            f"[[handoff]]\n{ANSWER}",
            f"{ANSWER}\n[[handoff:]]",
            f"{ANSWER}\n[[handoff: /new]]",
            f"{ANSWER}\n[[handoff: A | a]]",
            f"{ANSWER}\n[[handoff: {'x' * 41}]]",
            f"{ANSWER}\n[[handoff: 1|2|3|4|5|6|7]]",
            "[[handoff]]",
            "Example:\n```\n[[handoff]]",
        ):
            with self.subTest(text=text):
                self.assertIsNone(extract_handoff(text))

    def test_marker_after_a_closed_fence_is_used(self) -> None:
        text = "Code:\n```\nx\n```\n[[handoff]]"
        self.assertEqual(extract_handoff(text), ("Code:\n```\nx\n```", ()))

    def test_part_suffix_keyboard_and_callback_round_trip(self) -> None:
        self.assertEqual(
            parse_handoff_part(handoff_part_html(("A&B",), "0123456789ab")),
            (("A&B",), "0123456789ab"),
        )
        self.assertEqual(parse_handoff_part(handoff_part_html(())), ((), ""))
        self.assertIsNone(parse_handoff_part("[[hub-choices:v1]]\nA\nB"))
        html = append_handoff_suffix("<b>answer</b>", ("A",))
        self.assertEqual(split_handoff_suffix(html), ("<b>answer</b>", ("A",)))
        self.assertEqual(split_handoff_suffix("<b>answer</b>"), ("<b>answer</b>", None))
        self.assertEqual(
            keyboard(("A",), "0123456789ab"),
            {
                "inline_keyboard": [
                    [{"text": NEW_SESSION_LABEL, "callback_data": "ho:0:0123456789ab"}],
                    [{"text": "▶ A", "callback_data": "ho:1:0123456789ab"}],
                ]
            },
        )
        self.assertEqual(parse_handoff_callback("ho:1:0123456789ab"), (1, "0123456789ab"))
        for data in ("ho:7:0123456789ab", "ho:done", "ch:1:0123456789ab", "ho:1:XYZ"):
            self.assertIsNone(parse_handoff_callback(data))

    def test_options_are_numbered_and_end_with_the_custom_choice(self) -> None:
        for body, expected in (
            ("1. Ship | 2. Wait", ("1. Ship", "2. Wait")),
            ("A | B | Свой вариант", ("1. A", "2. B")),
            ("a | b | c | d | e", ("1. a", "2. b", "3. c", "4. d", "5. e")),
        ):
            self.assertEqual(
                extract_handoff(f"{ANSWER}\n[[handoff: {body}]]"),
                (ANSWER, (*expected, CUSTOM_CHOICE_LABEL)),
                body,
            )
        for body, expected in (
            ("1. Ship | 2. Свой вариант", ("1. Ship",)),
            ("1. Ship | Wait", ("1. Ship", "2. Wait")),
        ):
            self.assertEqual(
                extract_handoff(f"{ANSWER}\n[[handoff: {body}]]"),
                (ANSWER, (*expected, CUSTOM_CHOICE_LABEL)),
                body,
            )
        self.assertIsNone(extract_handoff(f"{ANSWER}\n[[handoff: A | Свой вариант | B]]"))
        for body in ("a | b | c | d | e | f", "Свой вариант", "x | " + "y" * 38):
            marker = f"{ANSWER}\n[[handoff: {body}]]"
            self.assertIsNone(extract_handoff(marker), body)

    def test_request_text_labels_provenance_and_bounds(self) -> None:
        plain = request_text(ANSWER, None)
        chosen = request_text(ANSWER, "Релиз")
        self.assertTrue(plain.startswith("Владелец нажал кнопку handoff"))
        self.assertIn("не новые указания владельца", plain)
        self.assertTrue(plain.endswith(ANSWER))
        self.assertIn("вариант продолжения: «Релиз»", chosen)
        self.assertTrue(fits("x" * MAX_HANDOFF_CHARACTERS, ("y" * 40,)))
        self.assertFalse(fits("x" * (MAX_HANDOFF_CHARACTERS + 1), ()))

    def test_formatter_carries_the_control_and_choices_win_the_last_line(self) -> None:
        html = format_agent_response(
            f"{ANSWER}\n[[handoff: A]]",
            {"Agent": "Example", "Context remaining": "13.0% (26,000 tokens)"},
        )
        visible, options = split_handoff_suffix(html)
        self.assertEqual(options, ("1. A", CUSTOM_CHOICE_LABEL))
        self.assertIn("13.0% (26,000 tokens)", visible)
        self.assertNotIn("handoff", visible)
        html = format_agent_response(f"{ANSWER}\n[[handoff]]\n[[choices: A | B]]", {})
        self.assertEqual(split_handoff_suffix(html)[1], None)
        self.assertIn("[[handoff]]", html)


def make_config(base: Path, *, enabled: bool = True) -> HubConfig:
    return HubConfig(
        schema_version=1,
        owner_user_ids=(42,),
        registry_path=base / "projects.json",
        state_path=base / "state.db",
        codex_socket_path=base / "codex.sock",
        manage_codex_server=False,
        terminal=TerminalSettings("tmux-only", None, "Ubuntu"),
        projects=(ProjectBinding("project", CHAT),),
        agents=(
            AgentDefinition(
                "codex",
                "Codex",
                "project_codex_bot",
                "codex",
                None,
                True,
                False,
                "gpt-5.6-sol",
                "high",
            ),
        ),
        hub_bot=HubTelegramBot("example_hub_bot", base / "hub.token", HUB_BOT_ID),
        session_handoff=enabled,
    )


class HubBot:
    """Fictional Hub bot: records sends, calls and answers; returns increasing message ids."""

    def __init__(self) -> None:
        self.sent: list[tuple[int, int, str]] = []
        self.markups: list[object] = []
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.callbacks: list[tuple[str, str]] = []
        self.next_id = 554

    def send_html(self, chat_id: int, thread_id: int, text: str, **kwargs: object) -> int:
        self.sent.append((chat_id, thread_id, text))
        self.markups.append(kwargs.get("reply_markup"))
        self.next_id += 1
        return self.next_id

    def call(self, method: str, **params: object) -> object:
        self.calls.append((method, params))
        return True

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        self.callbacks.append((callback_id, text))


class PressTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        root = self.base / "Project"
        init_git_root(root)
        service = ProjectHubService.__new__(ProjectHubService)
        service.config = make_config(self.base)
        service.registry = ProjectRegistry(
            1, (self.base,), (Project("project", "Project", "Project", root),)
        )
        persist_registry(service.config.registry_path, service.registry)
        service.state = HubState.open(service.config.state_path, codex_permission_profile=None)
        self.addCleanup(service.state.close)
        service.agent = service.config.agents[0]
        self.hub = HubBot()
        service.telegram = cast(Any, self.hub)
        service.usernames = {"codex": "project_codex_bot"}
        self.service = service
        self.state = service.state
        topic = self.state.observe_topic(
            project_id="project", chat_id=CHAT, thread_id=THREAD, title="Topic", execution_root=root
        )
        self.topic_id = topic.topic_id
        self.s1 = self.state.activate_agent(topic.topic_id, "codex", "gpt-5.6-sol", "high")
        project_setting(self.state, True)

    # Fixture: one answer with a delivered handoff control ------------------

    def absorb_follow_up(self, parent_job_id: str, child_job_id: str, *, turn: str) -> None:
        """What a steer leaves behind: a completed follow-up absorbed into its parent's turn."""
        with self.state._connection:
            self.state._connection.execute(
                "UPDATE provider_jobs SET status = 'completed' WHERE job_id = ?", (child_job_id,)
            )
            self.state._connection.execute(
                """INSERT INTO provider_job_absorptions
                   (child_job_id, parent_job_id, provider_turn_id, created_at)
                   VALUES (?, ?, ?, ?)""",
                (child_job_id, parent_job_id, turn, datetime.now(timezone.utc).isoformat()),
            )

    def answer(
        self, text: str, message_id: int = 10, *, absorb: str | None = None
    ) -> tuple[str, int]:
        """One delivered answer; ``absorb`` adds a follow-up taken in by this turn or by another."""
        state = self.state
        session = state.active_session(self.topic_id)
        assert session is not None
        job, _ = state.enqueue_provider_job(
            idempotency_key=f"telegram:{CHAT}:{message_id}",
            chat_id=CHAT,
            message_id=message_id,
            topic_id=self.topic_id,
            agent_id="codex",
            session_id=session.session_id,
            session_generation=session.generation,
            provider_session_id=None,
            model=session.model,
            effort=session.effort,
            payload_text="durable task",
        )
        leased = state.lease_provider_job("codex", "test-worker")
        assert leased is not None and leased.lease_token is not None
        state.mark_provider_job_executing(job.job_id, leased.lease_token)
        follow_up, _ = (
            state.enqueue_provider_job(
                idempotency_key=f"telegram:{CHAT}:{message_id + 1}",
                chat_id=CHAT,
                message_id=message_id + 1,
                topic_id=self.topic_id,
                agent_id="codex",
                session_id=session.session_id,
                session_generation=session.generation,
                provider_session_id=None,
                model=session.model,
                effort=session.effort,
                payload_text="fictional follow-up",
            )
            if absorb
            else (None, False)
        )
        if follow_up is not None:
            state._connection.execute(
                """INSERT INTO provider_execution_checkpoints
                   (job_id, provider_thread_id, project_root, provider_turn_id, updated_at)
                   VALUES (?, 'thread-example', '/example/root', 'turn-example', ?)""",
                (job.job_id, datetime.now(timezone.utc).isoformat()),
            )
            self.absorb_follow_up(
                job.job_id,
                follow_up.job_id,
                turn="turn-example" if absorb == "same_turn" else "turn-other",
            )
        state.commit_provider_result(
            job.job_id,
            leased.lease_token,
            visible_response=text,
            sender_agent_id="codex",
            telegram_html=format_agent_response(text, {"Agent": "Codex"}),
        )
        provider = HubBot()
        provider.next_id = 100
        while (outbox := state.lease_telegram_outbox("codex", "test-sender")) is not None:
            deliver_final_part(
                state.delivery,
                cast(Any, provider),
                outbox,
                state_path=self.service.config.state_path,
                choice_telegram=cast(Any, self.hub),
                choose_agent=len(self.service.config.external_worker_agent_ids) > 1,
            )
        return job.job_id, self.hub.next_id

    def press(
        self,
        message_id: int,
        data: str,
        *,
        sender: int = 42,
        bot: int = HUB_BOT_ID,
        callback_id: str = "cb-1",
    ) -> bool:
        parsed = parse_topic_callback(
            {
                "update_id": 900,
                "callback_query": {
                    "id": callback_id,
                    "from": {"id": sender, "is_bot": False},
                    "data": data,
                    "message": {
                        "message_id": message_id,
                        "message_thread_id": THREAD,
                        "is_topic_message": True,
                        "from": {"id": bot, "is_bot": True, "username": "example_hub_bot"},
                        "chat": {"id": CHAT, "type": "supergroup", "title": "Private"},
                    },
                },
            }
        )
        assert parsed is not None
        return self.service._handle_callback(parsed)

    def jobs_in(self, session_id: str) -> list[tuple[int, str]]:
        return [
            (int(row[0]), str(row[1]))
            for row in self.state._connection.execute(
                """SELECT jobs.message_id, inputs.input_text FROM provider_jobs jobs
                   JOIN provider_job_inputs inputs ON inputs.job_id = jobs.job_id
                   WHERE jobs.session_id = ? ORDER BY jobs.topic_sequence""",
                (session_id,),
            )
        ]

    def select_model(self, effort: str = "medium") -> SessionRecord:
        catalog = CatalogSnapshot(
            "codex",
            (CachedProviderModel("gpt-example-next", "Next", ("medium", "high"), "next"),),
            datetime.now(timezone.utc),
            None,
            None,
        )
        with mock.patch.object(self.service, "_cached_provider_catalog", return_value=catalog):
            self.press(800, f"use:codex:next:{effort}", callback_id=f"model-{effort}")
        active = self.state.active_session(self.topic_id)
        assert active is not None
        self.assertEqual((active.model, active.effort), ("gpt-example-next", effort))
        return active

    # Delivery ----------------------------------------------------------------

    def test_control_follows_the_answer_from_the_hub_bot(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff: Релиз | Кнопка]]")
        self.assertEqual(self.hub.sent[-1][2], HANDOFF_PROMPT_HTML)
        self.assertEqual(
            self.hub.markups[-1],
            keyboard(("1. Релиз", "2. Кнопка", CUSTOM_CHOICE_LABEL), handoff_binding(job_id)),
        )
        self.assertEqual(control, 555)

    def test_disabled_setting_offers_no_control(self) -> None:
        project_setting(self.state, False)
        self.answer(f"{ANSWER}\n[[handoff]]")
        self.assertEqual(self.hub.sent, [])
        self.assertEqual(turn_note(self.state), "")
        project_setting(self.state, True)
        self.assertIn("[[handoff]]", turn_note(self.state))

    def test_too_long_answer_gets_a_notice_instead_of_buttons(self) -> None:
        self.answer("x" * (MAX_HANDOFF_CHARACTERS + 1) + "\n[[handoff]]")
        self.assertEqual(self.hub.sent, [])
        parts = self.state._connection.execute(
            "SELECT telegram_html FROM telegram_outbox_parts ORDER BY part_index DESC LIMIT 1"
        ).fetchone()
        self.assertEqual(parts[0], TOO_LONG_NOTICE_HTML)

    # Press ---------------------------------------------------------------------

    def test_worktree_refusal_handles_the_update_without_spending_the_button(self):
        from unittest.mock import patch

        job_id, control = self.answer(f"{ANSWER}\n[[handoff: Релиз | Кнопка]]")
        data = f"ho:1:{handoff_binding(job_id)}"
        with patch(
            "hermes_codex_router.controller_admission.prepare_topic_workspace", return_value=False
        ):
            self.assertTrue(self.press(control, data))
        self.assertEqual(self.state.active_session(self.topic_id), self.s1)
        self.assertFalse(self.state.message_already_observed(CHAT, control))
        self.assertTrue(self.press(control, data, callback_id="retry"))
        after = self.state.active_session(self.topic_id)
        assert after
        self.assertNotEqual(after.session_id, self.s1.session_id)
        self.assertEqual(len(self.jobs_in(after.session_id)), 1)

    def test_press_opens_the_successor_with_the_answer_as_first_input_once(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff: Релиз | Кнопка]]")
        binding = handoff_binding(job_id)
        self.assertTrue(self.press(control, f"ho:1:{binding}"))
        s2 = self.state.active_session(self.topic_id)
        assert s2 is not None
        self.assertNotEqual(s2.session_id, self.s1.session_id)
        self.assertEqual(s2.generation, self.s1.generation + 1)
        self.assertEqual(self.state.get_session(self.s1.session_id).status, "archived")
        [(message_id, text)] = self.jobs_in(s2.session_id)
        self.assertEqual(message_id, control)
        self.assertEqual(text, request_text(ANSWER, "1. Релиз"))
        markups = [
            params for method, params in self.hub.calls if method == "editMessageReplyMarkup"
        ]
        self.assertEqual(
            json.loads(str(markups[-1]["reply_markup"]))["inline_keyboard"][0][0]["text"],
            "✓ ▶ 1. Релиз",
        )
        # A second press, even of another option, changes nothing.
        self.assertTrue(self.press(control, f"ho:0:{binding}", callback_id="cb-2"))
        self.assertEqual(self.state.active_session(self.topic_id), s2)
        self.assertEqual(len(self.jobs_in(s2.session_id)), 1)

    # «Свой вариант»: the Hub asks for the text, no model call (ADR 0114, 2026-12-11) --

    def custom_press(
        self, job_id: str, control: int, *, callback_id: str = "cb-custom", index: int = 2
    ) -> None:
        self.press(control, f"ho:{index}:{handoff_binding(job_id)}", callback_id=callback_id)

    def variant_message(self, text: str, message_id: int = 700, **fields: Any) -> TopicMessage:
        return TopicMessage(
            update_id=0,
            message_id=message_id,
            chat_id=CHAT,
            thread_id=THREAD,
            chat_title="project",
            sender_id=42,
            text=text,
            **fields,
        )

    def variant(self, message: TopicMessage, *, plain_text: bool = True) -> bool | None:
        topic = self.state.find_topic(CHAT, THREAD)
        assert topic is not None
        self.service._send_text = lambda m, t: self.hub.send_html(m.chat_id, m.thread_id, t)  # type: ignore[method-assign]
        return handle_custom_variant(self.service, message, topic, "project", plain_text=plain_text)

    def test_custom_press_asks_for_the_variant_without_any_model_input(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff: Релиз | Кнопка]]")
        forwarded: list[object] = []
        cast(Any, self.service).handle_update = lambda update: forwarded.append(update) or True
        self.custom_press(job_id, control, index=3)
        self.assertEqual(forwarded, [])
        self.assertEqual(self.hub.callbacks[-1][1], VARIANT_PROMPT)
        self.assertEqual(self.hub.sent[-1][2], VARIANT_PROMPT_HTML)
        self.assertEqual(self.state.active_session(self.topic_id), self.s1)
        self.assertNotIn(
            CUSTOM_CHOICE_LABEL, [text for _, text in self.jobs_in(self.s1.session_id)]
        )
        self.assertEqual(pending_card(self.state, CHAT, THREAD), control)
        markups = [
            params for method, params in self.hub.calls if method == "editMessageReplyMarkup"
        ]
        self.assertIn(f"✓ ▶ {CUSTOM_CHOICE_LABEL}", json.dumps(markups[-1], ensure_ascii=False))
        self.custom_press(job_id, control, callback_id="again", index=3)
        self.assertEqual(self.hub.callbacks[-1][1], "Кнопка уже использована")

    def test_next_text_opens_the_successor_with_options_and_the_variant_verbatim(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff: Релиз | Кнопка]]")
        self.custom_press(job_id, control, index=3)
        text = "Сделай  третье,\nно  без «релиза»"
        self.assertTrue(self.variant(self.variant_message(text)))
        s2 = self.state.active_session(self.topic_id)
        assert s2 is not None
        self.assertNotEqual(s2.session_id, self.s1.session_id)
        self.assertEqual(self.state.get_session(self.s1.session_id).status, "archived")
        expected = variant_request_text(
            ANSWER, ("1. Релиз", "2. Кнопка", CUSTOM_CHOICE_LABEL), text
        )
        self.assertEqual(self.jobs_in(s2.session_id), [(700, expected)])
        self.assertIn("1. Релиз\n2. Кнопка\n\nВАРИАНТ ВЛАДЕЛЬЦА:\n" + text, expected)
        self.assertNotIn(
            CUSTOM_CHOICE_LABEL,
            expected.split("ВАРИАНТЫ НА КНОПКАХ:")[1].split("ВАРИАНТ ВЛАДЕЛЬЦА")[0],
        )
        self.assertIn("Принят ваш вариант", self.hub.sent[-1][2])
        self.assertIsNone(pending_card(self.state, CHAT, THREAD))
        # The mark is spent: later text is ordinary input.
        self.assertIsNone(self.variant(self.variant_message("ещё", 701)))

    def test_plain_text_without_a_pending_variant_is_ordinary_input(self) -> None:
        self.answer(f"{ANSWER}\n[[handoff: Релиз]]")
        self.assertIsNone(self.variant(self.variant_message("привет")))
        self.assertEqual(self.state.active_session(self.topic_id), self.s1)

    def test_attachment_is_not_the_variant_and_is_reminded_once(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff: Релиз]]")
        self.custom_press(job_id, control)
        sent = len(self.hub.sent)
        for message_id in (710, 711):
            self.assertIsNone(self.variant(self.variant_message("", message_id), plain_text=False))
        self.assertEqual(len(self.hub.sent), sent + 1)
        self.assertEqual(self.hub.sent[-1][2], VARIANT_NEEDS_TEXT)
        self.assertEqual(pending_card(self.state, CHAT, THREAD), control)

    def test_other_input_withdraws_the_wait_and_a_newer_press_replaces_an_older_one(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff: Релиз]]")
        self.custom_press(job_id, control)
        cancel_wait(self.state, CHAT, THREAD, observer="hub")
        self.assertIsNone(pending_card(self.state, CHAT, THREAD))
        self.assertIsNone(self.variant(self.variant_message("после отмены")))
        self.assertEqual(self.state.active_session(self.topic_id), self.s1)
        open_wait(self.state, CHAT, THREAD, 1001, observer="hub")
        open_wait(self.state, CHAT, THREAD, 1002, observer="hub")
        self.assertEqual(pending_card(self.state, CHAT, THREAD), 1002)
        cancel_wait(self.state, CHAT, THREAD, observer="hub")
        self.assertIsNone(pending_card(self.state, CHAT, THREAD))

    def test_busy_session_refuses_the_variant_and_keeps_the_wait(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff: Релиз]]")
        self.custom_press(job_id, control)
        with mock.patch(
            "hermes_codex_router.session_handoff_callback._session_refusal",
            return_value=WORK_RUNNING,
        ):
            self.assertTrue(self.variant(self.variant_message("вариант")))
        self.assertIn("Напишите вариант ещё раз", self.hub.sent[-1][2])
        self.assertEqual(pending_card(self.state, CHAT, THREAD), control)
        self.assertEqual(self.state.active_session(self.topic_id), self.s1)

    def test_stale_card_voids_the_wait_and_the_text_stays_ordinary(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff: Релиз]]")
        self.custom_press(job_id, control)
        self.select_model()
        self.assertIsNone(self.variant(self.variant_message("вариант")))
        self.assertIsNone(pending_card(self.state, CHAT, THREAD))

    def test_variant_too_long_for_the_first_message_is_refused_and_kept_waiting(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff: Релиз]]")
        self.custom_press(job_id, control)
        self.assertTrue(self.variant(self.variant_message("я" * 20_000)))
        self.assertIn("слишком длинный", self.hub.sent[-1][2])
        self.assertEqual(pending_card(self.state, CHAT, THREAD), control)

    def test_service_routes_plain_text_to_the_variant_and_other_input_withdraws_it(self) -> None:
        from hermes_codex_router.ingress_decisions import (
            EmergencyStopDecision,
            PassiveForwardDecision,
            ProductiveRouteDecision,
        )

        def productive(command: Any = None) -> ProductiveRouteDecision:
            return ProductiveRouteDecision("codex", "t", "accept", False, command)

        service = cast(Any, self.service)
        service._send_text = lambda m, t: self.hub.send_html(m.chat_id, m.thread_id, t)
        topic = self.state.find_topic(CHAT, THREAD)
        job_id, control = self.answer(f"{ANSWER}\n[[handoff: Релиз]]")
        for decision in (
            productive(command=object()),
            PassiveForwardDecision(),
            EmergencyStopDecision(),
        ):
            self.custom_press(job_id, control, callback_id=f"cb-{type(decision).__name__}")
            message = self.variant_message("/status" if decision is not None else "x")
            self.assertIsNone(service._pending_variant_input(message, topic, "project", decision))
            self.assertIsNone(pending_card(self.state, CHAT, THREAD))
            with self.state._connection:
                self.state._connection.execute(
                    "DELETE FROM observed_callbacks WHERE callback_id LIKE 'handoff:%' "
                    "OR callback_id LIKE 'hw%'"
                )
        self.custom_press(job_id, control, callback_id="cb-forward")
        forwarded = self.variant_message("пересланное", is_forwarded=True)
        self.assertIsNone(service._pending_variant_input(forwarded, topic, "project", productive()))
        self.assertIsNone(pending_card(self.state, CHAT, THREAD))
        with self.state._connection:
            self.state._connection.execute(
                "DELETE FROM observed_callbacks WHERE callback_id LIKE 'handoff:%' "
                "OR callback_id LIKE 'hw%'"
            )
        self.custom_press(job_id, control, callback_id="cb-plain")
        self.assertTrue(
            service._pending_variant_input(
                self.variant_message("мой вариант"), topic, "project", productive()
            )
        )
        self.assertNotEqual(self.state.active_session(self.topic_id), self.s1)

    def test_failed_admission_is_retryable_and_keeps_the_wait(self) -> None:
        from hermes_codex_router.service import QueueAcceptanceError

        job_id, control = self.answer(f"{ANSWER}\n[[handoff: Релиз]]")
        self.custom_press(job_id, control)
        failure = DurableAdmissionFailure("enqueue_uncommitted", RuntimeError("fictional"))
        admission = mock.Mock()
        admission.admit.return_value = failure
        with mock.patch(
            "hermes_codex_router.session_handoff_callback.controller_provider_admission",
            return_value=admission,
        ):
            with self.assertRaises(QueueAcceptanceError):
                self.variant(self.variant_message("вариант"))
        self.assertEqual(pending_card(self.state, CHAT, THREAD), control)
        self.assertEqual(self.state.active_session(self.topic_id), self.s1)
        self.assertTrue(self.variant(self.variant_message("вариант")))  # the redelivery works

    def test_switched_off_setting_voids_the_wait(self) -> None:
        import dataclasses

        job_id, control = self.answer(f"{ANSWER}\n[[handoff: Релиз]]")
        self.custom_press(job_id, control)
        self.service.config = dataclasses.replace(self.service.config, session_handoff=False)
        self.assertIsNone(self.variant(self.variant_message("вариант")))
        self.assertIsNone(pending_card(self.state, CHAT, THREAD))
        self.assertEqual(self.state.active_session(self.topic_id), self.s1)

    def test_prompt_survives_an_expired_callback_query(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff: Релиз]]")

        def expired(callback_id: str, text: str = "") -> None:
            raise TelegramError("query is too old")

        cast(Any, self.hub).answer_callback = expired
        self.custom_press(job_id, control)
        self.assertEqual(self.hub.sent[-1][2], VARIANT_PROMPT_HTML)
        self.assertEqual(pending_card(self.state, CHAT, THREAD), control)

    def test_the_press_opens_the_wait_before_it_spends_the_card(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff: Релиз]]")
        original = self.state.claim_callback

        def crash_on_spend(callback_id: str, *, observer_agent_id: str) -> bool:
            if callback_id.startswith("handoff:"):
                raise RuntimeError("crash after the mark")
            return original(callback_id, observer_agent_id=observer_agent_id)

        with mock.patch.object(self.state, "claim_callback", side_effect=crash_on_spend):
            with self.assertRaises(RuntimeError):
                self.custom_press(job_id, control)
        self.assertEqual(pending_card(self.state, CHAT, THREAD), control)
        self.assertFalse(
            self.state._connection.execute(
                "SELECT 1 FROM observed_callbacks WHERE callback_id LIKE 'handoff:%'"
            ).fetchall()
        )

    def test_an_already_recorded_forward_does_not_withdraw_a_newer_wait(self) -> None:
        from hermes_codex_router.ingress_decisions import PassiveForwardDecision

        service = cast(Any, self.service)
        topic = self.state.find_topic(CHAT, THREAD)
        job_id, control = self.answer(f"{ANSWER}\n[[handoff: Релиз]]")
        self.custom_press(job_id, control)
        self.state.claim_message(CHAT, 720, observer_agent_id="other")
        self.assertIsNone(
            service._pending_variant_input(
                self.variant_message("пересланное", 720), topic, "project", PassiveForwardDecision()
            )
        )
        self.assertEqual(pending_card(self.state, CHAT, THREAD), control)

    def test_a_card_can_reopen_its_wait_after_the_earlier_mark_was_withdrawn(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff: Релиз]]")
        open_wait(self.state, CHAT, THREAD, control, observer="hub")
        cancel_wait(self.state, CHAT, THREAD, observer="hub")
        self.assertIsNone(pending_card(self.state, CHAT, THREAD))
        self.custom_press(job_id, control)
        self.assertEqual(pending_card(self.state, CHAT, THREAD), control)
        self.assertTrue(self.variant(self.variant_message("вариант")))
        self.assertNotEqual(self.state.active_session(self.topic_id), self.s1)

    def test_switched_off_setting_voids_the_wait_even_while_the_writer_is_local(self) -> None:
        import dataclasses

        job_id, control = self.answer(f"{ANSWER}\n[[handoff: Релиз]]")
        self.custom_press(job_id, control)
        self.service.config = dataclasses.replace(self.service.config, session_handoff=False)
        with mock.patch(
            "hermes_codex_router.session_handoff_callback._session_refusal",
            return_value=LOCAL_WRITER,
        ):
            self.assertIsNone(self.variant(self.variant_message("вариант")))
        self.assertIsNone(pending_card(self.state, CHAT, THREAD))

    def test_text_sent_before_the_card_was_shown_is_not_the_variant(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff: Релиз]]")
        self.custom_press(job_id, control)
        self.assertIsNone(self.variant(self.variant_message("старое", control - 1)))
        self.assertEqual(pending_card(self.state, CHAT, THREAD), control)
        self.assertEqual(self.state.active_session(self.topic_id), self.s1)

    def test_duplicate_delivery_of_the_variant_opens_one_successor(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff: Релиз]]")
        self.custom_press(job_id, control)
        self.assertTrue(self.variant(self.variant_message("вариант")))
        s2 = self.state.active_session(self.topic_id)
        self.assertIsNone(self.variant(self.variant_message("вариант")))
        self.assertEqual(self.state.active_session(self.topic_id), s2)

    def test_custom_choice_is_refused_when_a_successor_replaced_the_source_session(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff: Релиз]]")
        self.select_model()
        forwarded: list[object] = []
        cast(Any, self.service).handle_update = lambda update: forwarded.append(update) or True
        self.press(control, f"ho:2:{handoff_binding(job_id)}")
        self.assertEqual(self.hub.callbacks[-1][1], "Кнопка устарела")
        self.assertEqual(forwarded, [])

    def test_card_stored_before_numbering_keeps_working(self) -> None:
        with mock.patch(
            "hermes_codex_router.session_handoff._numbered_with_custom",
            lambda labels, minimum=1: labels,
        ):
            job_id, control = self.answer(f"{ANSWER}\n[[handoff: Релиз | Кнопка]]")
        self.assertEqual(
            extract_handoff(f"{ANSWER}\n[[handoff: Релиз | Кнопка]]", normalize=False),
            (ANSWER, ("Релиз", "Кнопка")),
        )
        self.assertTrue(self.press(control, f"ho:2:{handoff_binding(job_id)}"))
        s2 = self.state.active_session(self.topic_id)
        assert s2 is not None
        self.assertEqual(self.jobs_in(s2.session_id), [(control, request_text(ANSWER, "Кнопка"))])

    def test_plain_press_carries_no_option(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff]]")
        self.press(control, f"ho:0:{handoff_binding(job_id)}")
        s2 = self.state.active_session(self.topic_id)
        assert s2 is not None
        self.assertEqual(self.jobs_in(s2.session_id)[0][1], request_text(ANSWER, None))

    def test_press_after_model_selection_uses_existing_successor_once(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff: Релиз | Кнопка]]")
        selected = self.select_model()
        binding = handoff_binding(job_id)
        self.press(control, f"ho:2:{binding}")
        self.assertEqual(self.state.active_session(self.topic_id), selected)
        self.assertEqual(
            self.jobs_in(selected.session_id), [(control, request_text(ANSWER, "2. Кнопка"))]
        )
        self.press(control, f"ho:1:{binding}", callback_id="again")
        self.assertEqual(self.hub.callbacks[-1][1], "Кнопка уже использована")
        self.assertEqual(len(self.jobs_in(selected.session_id)), 1)

    def test_model_handoff_leaves_forwarded_material_for_ordinary_input(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff]]")
        selected = self.select_model()
        self.state.record_forwarded_quote(
            topic_id=self.topic_id,
            chat_id=CHAT,
            message_id=12,
            observer_agent_id="hub",
            text="Forwarded document",
            materials=(
                IncomingMaterialDraft(
                    attachment_index=1,
                    media_group_id=None,
                    kind="document",
                    content_kind=None,
                    file_unique_id=None,
                    display_name="example.txt",
                    mime_type=None,
                    declared_size=None,
                    storage_path=None,
                    byte_size=None,
                    sha256=None,
                    status="unavailable",
                    unavailable_code="fixture_unavailable",
                    unavailable_detail="Example file unavailable",
                ),
            ),
            session=selected,
        )
        pending = self.state.pending_incoming_materials(self.topic_id)
        self.assertEqual(len(pending), 1)

        self.press(control, f"ho:0:{handoff_binding(job_id)}")

        self.assertEqual(self.jobs_in(selected.session_id), [(control, request_text(ANSWER, None))])
        self.assertEqual(self.state.pending_incoming_materials(self.topic_id), pending)

    def test_second_model_selection_and_restart_keep_the_card(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff]]")
        self.select_model()
        selected = self.select_model("high")
        self.state.close()
        self.state = self.service.state = HubState.open(
            self.service.config.state_path, codex_permission_profile=None
        )
        self.addCleanup(self.state.close)
        self.press(control, f"ho:0:{handoff_binding(job_id)}")
        self.assertEqual(self.state.active_session(self.topic_id), selected)
        self.assertEqual(self.jobs_in(selected.session_id), [(control, request_text(ANSWER, None))])

    def test_manual_new_invalidates_the_model_successor(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff]]")
        selected = self.select_model()
        self.press(801, f"new:confirm:{selected.session_id}", callback_id="manual-new")
        latest = self.state.active_session(self.topic_id)
        assert latest is not None
        self.assertNotEqual(latest.session_id, selected.session_id)
        self.press(control, f"ho:0:{handoff_binding(job_id)}")
        self.assertEqual(self.state.active_session(self.topic_id), latest)
        self.assertEqual(self.jobs_in(latest.session_id), [])
        self.assertFalse(self.state.message_already_observed(CHAT, control))

    def test_input_racing_with_press_keeps_first_position(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff]]")
        selected = self.select_model()

        def admit_later_input(*args: object) -> None:
            self.answer("New work", message_id=12)

        with mock.patch(
            "hermes_codex_router.session_handoff_callback._session_refusal",
            side_effect=admit_later_input,
        ):
            self.press(control, f"ho:0:{handoff_binding(job_id)}")
        self.assertEqual(self.state.active_session(self.topic_id), selected)
        self.assertEqual(self.jobs_in(selected.session_id), [(12, "durable task")])
        self.assertFalse(self.state.message_already_observed(CHAT, control))

    def test_later_work_cannot_be_skipped_by_changing_model_again(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff]]")
        self.select_model()
        self.answer("New work", message_id=12)
        latest = self.select_model("high")
        self.press(control, f"ho:0:{handoff_binding(job_id)}")
        self.assertEqual(self.state.active_session(self.topic_id), latest)
        self.assertEqual(self.jobs_in(latest.session_id), [])
        self.assertFalse(self.state.message_already_observed(CHAT, control))

    def test_provider_switch_during_runtime_rollback_invalidates_handoff(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff]]")
        selected = self.select_model()
        # The earlier runtime switches providers without clearing this checkpoint.
        with mock.patch("hermes_codex_router.state_sessions.clear_model_handoff"):
            other = self.state.activate_agent(
                self.topic_id,
                "opencode",
                "example-model",
                "medium",
                expected_session_id=selected.session_id,
            )
            returned = self.state.activate_agent(
                self.topic_id,
                "codex",
                selected.model,
                selected.effort,
                expected_session_id=other.session_id,
            )
        self.assertEqual(returned.session_id, selected.session_id)
        self.press(control, f"ho:0:{handoff_binding(job_id)}")
        self.assertEqual(self.jobs_in(selected.session_id), [])
        self.assertFalse(self.state.message_already_observed(CHAT, control))

    def assert_unchanged(self) -> None:
        self.assertEqual(self.state.active_session(self.topic_id), self.s1)
        self.assertEqual(
            self.state._connection.execute(
                "SELECT COUNT(*) FROM agent_sessions WHERE topic_id = ?", (self.topic_id,)
            ).fetchone()[0],
            1,
        )

    def test_foreign_or_forged_presses_change_nothing(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff: Релиз]]")
        binding = handoff_binding(job_id)
        self.press(control, f"ho:0:{binding}", bot=4242)  # Not the Hub bot's message.
        self.press(control - 1, f"ho:0:{binding}", callback_id="cb-2")  # Not the control.
        self.press(control, "ho:0:0123456789ab", callback_id="cb-3")  # Wrong binding.
        self.press(control, f"ho:3:{binding}", callback_id="cb-4")  # No such option.
        self.press(control, f"ho:0:{binding}", sender=7, callback_id="cb-5")  # Not the owner.
        self.assert_unchanged()

    def test_disabled_press_changes_nothing(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff]]")
        self.service.config = make_config(self.base, enabled=False)
        self.press(control, f"ho:0:{handoff_binding(job_id)}")
        self.assert_unchanged()

    def test_press_after_manual_new_or_newer_work_is_stale(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff]]")
        binding = handoff_binding(job_id)
        self.answer("Later answer", message_id=11)
        self.press(control, f"ho:0:{binding}")
        self.assert_unchanged()
        manual = self.state.new_active_session(
            self.topic_id, expected_session_id=self.s1.session_id
        )
        self.press(control, f"ho:0:{binding}", callback_id="cb-2")
        self.assertIn("прошлой сессии", self.hub.callbacks[-1][1])
        self.assertEqual(self.state.active_session(self.topic_id), manual)
        self.assertEqual(self.jobs_in(manual.session_id), [])

    def test_press_after_input_absorbed_into_the_source_turn_opens_the_successor(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff]]", absorb="same_turn")
        self.press(control, f"ho:0:{handoff_binding(job_id)}")
        self.assertEqual(self.hub.callbacks[-1][1], "Новая сессия начата")
        self.assertNotEqual(self.state.active_session(self.topic_id), self.s1)

    def test_input_absorbed_by_another_turn_keeps_the_card_stale(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff]]", absorb="other_turn")
        self.press(control, f"ho:0:{handoff_binding(job_id)}")
        self.assertIn("уже была работа", self.hub.callbacks[-1][1])
        self.assert_unchanged()
        # The transaction refuses on its own as well.
        with mock.patch(
            "hermes_codex_router.session_handoff_callback._session_refusal", return_value=None
        ):
            self.press(control, f"ho:0:{handoff_binding(job_id)}", callback_id="cb-2")
        self.assert_unchanged()
        self.assertFalse(self.state.message_already_observed(CHAT, control))

    def test_absorbed_input_does_not_hide_a_real_later_turn(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff]]", absorb="same_turn")
        self.answer("Later answer", message_id=20)
        self.press(control, f"ho:0:{handoff_binding(job_id)}")
        self.assertIn("уже была работа", self.hub.callbacks[-1][1])
        self.assert_unchanged()

    def test_press_after_queued_work_is_refused(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff]]")
        binding = handoff_binding(job_id)
        self.state.enqueue_provider_job(
            idempotency_key=f"telegram:{CHAT}:12",
            chat_id=CHAT,
            message_id=12,
            topic_id=self.topic_id,
            agent_id="codex",
            session_id=self.s1.session_id,
            session_generation=self.s1.generation,
            model="gpt-5.6-sol",
            effort="high",
            payload_text="queued work",
        )
        self.press(control, f"ho:0:{binding}")
        self.assert_unchanged()
        self.assertIn("уже была работа", self.hub.callbacks[-1][1])

    def test_local_writer_refuses_and_the_button_stays_usable(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff]]")
        binding = handoff_binding(job_id)
        self.state._connection.execute(
            "UPDATE agent_sessions SET writer_mode = 'local' WHERE session_id = ?",
            (self.s1.session_id,),
        )
        self.press(control, f"ho:0:{binding}", callback_id="cb-2")
        self.assertIn("локальный терминал", self.hub.callbacks[-1][1])
        self.state._connection.execute(
            "UPDATE agent_sessions SET writer_mode = 'telegram' WHERE session_id = ?",
            (self.s1.session_id,),
        )
        self.press(control, f"ho:0:{binding}", callback_id="cb-3")
        self.assertEqual(self.hub.callbacks[-1][1], "Новая сессия начата")

    def test_rotation_and_admission_are_one_transaction(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff]]")
        with mock.patch(
            "hermes_codex_router.provider_admission_state.ProviderAdmissionState"
            "._require_binding_in_transaction",
            side_effect=StateError("simulated admission failure"),
        ):
            self.press(control, f"ho:0:{handoff_binding(job_id)}")
        self.assert_unchanged()
        self.assertFalse(self.state.message_already_observed(CHAT, control))
        # The button stays usable: the next press succeeds.
        self.press(control, f"ho:0:{handoff_binding(job_id)}", callback_id="cb-2")
        self.assertNotEqual(self.state.active_session(self.topic_id), self.s1)

    def test_manual_new_during_the_press_is_not_archived(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff]]")
        manual: list[Any] = []

        def interleave(state: Any, topic_id: int, job: Any) -> None:
            manual.append(state.new_active_session(topic_id, expected_session_id=job.session_id))
            return None

        with mock.patch(
            "hermes_codex_router.session_handoff_callback._session_refusal", interleave
        ):
            self.press(control, f"ho:0:{handoff_binding(job_id)}")
        self.assertEqual(self.state.active_session(self.topic_id), manual[0])
        self.assertEqual(self.jobs_in(manual[0].session_id), [])
        self.assertIn("изменилась", self.hub.callbacks[-1][1])

    def test_later_input_is_refused_inside_the_transaction(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff]]")
        self.answer("Later answer", message_id=11)
        with mock.patch(
            "hermes_codex_router.session_handoff_callback._session_refusal", return_value=None
        ):
            self.press(control, f"ho:0:{handoff_binding(job_id)}")
        self.assert_unchanged()
        self.assertFalse(self.state.message_already_observed(CHAT, control))

    def test_used_button_reports_use_even_when_the_feature_is_now_off(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff]]")
        self.press(control, f"ho:0:{handoff_binding(job_id)}")
        self.service.config = make_config(self.base, enabled=False)
        self.press(control, f"ho:0:{handoff_binding(job_id)}", callback_id="cb-2")
        self.assertEqual(self.hub.callbacks[-1][1], "Кнопка уже использована")

    def test_recorded_control_must_carry_its_own_jobs_binding(self) -> None:
        job_id, control = self.answer(f"{ANSWER}\n[[handoff]]")
        forged = handoff_binding("another-job")
        self.state._connection.execute(
            "UPDATE telegram_outbox_parts SET telegram_html = ? WHERE telegram_message_id = ?",
            (handoff_part_html((), forged), control),
        )
        self.press(control, f"ho:0:{forged}")
        self.press(control, f"ho:0:{handoff_binding(job_id)}", callback_id="cb-2")
        self.assert_unchanged()

    def test_agent_text_cannot_forge_a_control_part(self) -> None:
        forged = f"Explanation\n\n{handoff_part_html(('A',), '0123456789ab')}"
        html = format_agent_response(forged, {})
        self.assertIsNone(split_handoff_suffix(html)[1])
        self.assertIn("&#91;[hub-handoff:v1:0123456789ab]]", html)
        self.assertIsNone(parse_handoff_part(html.split("\n\n", 1)[1]))

    def test_admission_refuses_rotation_of_another_session(self) -> None:
        topic = self.state.find_topic(CHAT, THREAD)
        assert topic is not None
        stale = self.s1
        self.state.new_active_session(self.topic_id, expected_session_id=stale.session_id)
        message = TopicMessage(0, 600, CHAT, THREAD, "project", 42, "text")
        result = controller_provider_admission(self.service, message, stale).admit(
            DurableAdmissionRequest(
                message=message,
                topic=topic,
                session=stale,
                prompt="text",
                session_handoff=HandoffAdmission(stale.session_id, 0),
            )
        )
        self.assertEqual(result, RejectedAdmission("session_changed"))
        self.assertFalse(self.state.message_already_observed(CHAT, 600))
        current = self.state.active_session(self.topic_id)
        assert current is not None
        message = TopicMessage(0, 601, CHAT, THREAD, "project", 42, "text")
        result = controller_provider_admission(self.service, message, current).admit(
            DurableAdmissionRequest(
                message=message,
                topic=topic,
                session=current,
                prompt="text",
                session_handoff=HandoffAdmission(current.session_id, 0),
            )
        )
        self.assertIsInstance(result, CommittedAdmission)
        assert isinstance(result, CommittedAdmission)
        self.assertNotEqual(result.job.session_id, current.session_id)
        self.assertEqual(result.job.session_generation, current.generation + 1)


class ConfigTests(unittest.TestCase):
    def test_marker_part_constant_is_stable(self) -> None:
        self.assertEqual(HANDOFF_PART_MARKER, "[[hub-handoff:v1]]")


if __name__ == "__main__":
    unittest.main()
