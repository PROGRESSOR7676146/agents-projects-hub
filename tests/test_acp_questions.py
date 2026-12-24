"""Native questions cross the real worker, sender and Controller boundaries."""

import unittest
from dataclasses import replace
from typing import Any

from tests import test_acp_worker
from tests.fault_matrix_support import OWNER_ID, RecordingBot


class Bot(RecordingBot):
    def __init__(self):
        super().__init__()
        self.toasts = []
        self.cards = []

    def send_html(self, chat_id, thread_id, html, **kwargs):
        self.sent.append((chat_id, thread_id, html))
        if kwargs.get("reply_markup"):
            self.cards.append(kwargs["reply_markup"])
        return 780

    def answer_callback(self, callback_id, text):
        self.toasts.append(text)

    def call(self, method, **kwargs):
        return True


class FormTests(unittest.TestCase):
    h: Any
    setUp = test_acp_worker.WorkerTest.setUp
    run_job = test_acp_worker.WorkerTest.run_job
    enqueue = test_acp_worker.WorkerTest.enqueue
    statuses = test_acp_worker.WorkerTest.statuses

    def configure(self):
        c = self.h.config
        self.h.config = replace(
            c,
            hub_bot=replace(c.hub_bot, telegram_user_id=10001),
            agents=tuple(
                replace(a, acp_questions=True) if a.runtime == "antigravity" else a
                for a in c.agents
            ),
        )
        self.bot = Bot()

    def open(self, queue):
        from hermes_codex_router.acp_questions import Question

        q = Question(queue, "antigravity-session-1")
        self.assertTrue(q.enabled)
        q.offer(("Pick <one>", {"a": "Blue", "b": "Red"}))
        sender = self.h.sender(hub=self.bot)
        try:
            for _ in range(4):
                sender.run_cycle()
        finally:
            sender.close()
        self.assertEqual(len(self.bot.cards), 1)
        self.assertIn("Pick &lt;one&gt;", str(self.bot.sent))
        return q

    def press(self, index, sender: Any = OWNER_ID, **changes):
        card = self.h.update(780, 936, "Question")["message"]
        card.update({"from": {"id": 10001, "is_bot": True}, "reply_markup": self.bot.cards[0]})
        card.update(changes)
        data = self.bot.cards[0]["inline_keyboard"][index][0]["callback_data"]
        c = self.h.controller()
        c.telegram = self.bot
        try:
            c.handle_update(
                {
                    "update_id": 801,
                    "callback_query": {
                        "id": str(len(self.bot.toasts) + 1),
                        "message": card,
                        "from": {"id": sender, "is_bot": False},
                        "data": data,
                    },
                }
            )
        finally:
            c.close()

    def test_bound_first_answer_and_stale(self):
        self.configure()

        def exercise(queue):
            q = self.open(queue)
            self.press(0, sender=OWNER_ID + 1)
            self.press(0, message_id=779)
            self.press(0, message_thread_id=937)
            self.press(0, **{"from": {"id": 10002, "is_bot": True}})
            self.press(0, forward_origin={"type": "user"})
            self.press(0, reply_markup={})
            self.assertIsNone(q.poll())
            self.press(1)
            self.press(0)
            self.assertEqual(q.poll(), {"choice": "b"})
            q.close()
            self.press(0)

        self.run_job(exercise)
        self.assertEqual(self.statuses(), ["result_ready"])

    def test_custom_text_must_reply_to_card_and_is_not_a_new_job(self):
        self.configure()

        def exercise(queue):
            q = self.open(queue)
            self.press(2)
            self.assertIsNone(q.poll())
            msg = self.h.update(810, 936, "Turquoise")
            msg["message"]["reply_to_message"] = {
                "message_id": 780,
                "from": {"id": 10001, "is_bot": True},
                "chat": msg["message"]["chat"],
                "text": "Question",
            }
            c = self.h.controller()
            c.telegram = self.bot
            try:
                self.assertTrue(c.handle_update(msg))
                self.assertEqual(q.poll(), {"text": "Turquoise"})
                q.close()
                self.assertTrue(c.handle_update(msg))
            finally:
                c.close()

        self.run_job(exercise)
        self.assertEqual(self.statuses(), ["result_ready"])

    def test_lease_loss_invalidates_card(self):
        self.configure()

        def exercise(queue):
            q = self.open(queue)
            with queue.state._immediate_transaction():
                queue.state._connection.execute("UPDATE provider_jobs SET lease_token='other'")
            self.press(1)
            with self.assertRaises(RuntimeError):
                q.poll()
            q.close()
            with queue.state._immediate_transaction():
                queue.state._connection.execute(
                    "UPDATE provider_jobs SET lease_token=?", (queue.token,)
                )

        self.run_job(exercise)
        self.assertEqual(self.statuses(), ["result_ready"])

    def test_unconfirmed_card_cannot_start_an_ordinary_turn(self):
        self.configure()
        c = self.h.controller()
        c.telegram = self.bot
        try:
            msg = self.h.update(810, 936, "Turquoise")
            msg["message"]["reply_to_message"] = {
                "message_id": 780,
                "from": {"id": 10001, "is_bot": True},
                "chat": msg["message"]["chat"],
                "text": "Вопрос Antigravity\nColor?",
            }
            self.assertTrue(c.handle_update(msg))
        finally:
            c.close()
        self.assertEqual(self.statuses(), ["queued"])

    def test_ambiguous_send_is_never_repeated(self):
        from hermes_codex_router.acp_questions import Question, deliver_question

        self.configure()

        class Lost(Bot):
            def send_html(self, *args, **kwargs):
                self.cards.append(kwargs["reply_markup"])
                raise TimeoutError

        def exercise(queue):
            bot = Lost()
            q = Question(queue, "antigravity-session-1")
            q.offer(("Color?", {"a": "Red", "b": "Blue"}))
            s = self.h.sender(hub=bot)
            try:
                with self.assertRaises(TimeoutError):
                    deliver_question(s)
                self.assertFalse(deliver_question(s))
                self.assertEqual(len(bot.cards), 1)
                with self.assertRaises(RuntimeError):
                    q.poll()
            finally:
                s.close()
                q.close()

        self.run_job(exercise)
        self.assertEqual(self.statuses(), ["result_ready"])

    def test_off_by_default_and_unsupported_forms(self):
        from hermes_codex_router.acp_questions import Question

        def exercise(queue):
            self.assertFalse(Question.supported(queue))
            with self.assertRaises(RuntimeError):
                Question(queue, "antigravity-session-1").offer(("Pick", {"a": "Red", "b": "Blue"}))

        self.run_job(exercise)
        self.assertEqual(self.statuses(), ["result_ready"])
