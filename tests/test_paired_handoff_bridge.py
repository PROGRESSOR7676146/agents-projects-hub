"""A reader-first release cannot produce a wait that its predecessor would misroute."""

import unittest
from unittest.mock import patch

from hermes_codex_router import artifact_capabilities as caps
from hermes_codex_router.custom_choice_wait import pending_card
from tests import test_paired_handoff as pairs
from tests import test_session_handoff as fixture

REPORT = "Saved files.\nЗавершение подтверждаю."


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.o = pairs.PairTests("test_author_custom_wait_no_leak_to_other_agent")
        self.o.set_up_state()
        self.addCleanup(self.o.doCleanups)

    def test_published_policy_sends_notice_not_an_action(self):
        self.o.legacy_card()
        self.assertIn("откат", self.o.provider.sent[-1][-1])
        self.assertFalse(self.o.keys)

    def test_stale_controls_refuse_before_selection_or_immediate_closeout(self):
        o = self.o
        with patch.object(caps, "PAIRED_HANDOFF_WRITES", True):
            o.card("")
        o.restart()
        for side in (0, 1):
            o.click(side, first=True)
            self.assertIn("откат", o.hub.callbacks[-1][1])
        self.assertEqual(o.count(), 1)
        self.assertIsNone(pending_card(o.state, fixture.CHAT, fixture.THREAD))

    def test_second_step_survives_restart_but_cannot_open_a_new_wait(self):
        o = self.o
        with patch.object(caps, "PAIRED_HANDOFF_WRITES", True):
            o.card()
            o.click(1, first=True)
        o.restart()
        for step in (-1, 1):
            o.click(step)
            self.assertIn("откат", o.hub.callbacks[-1][1])
        self.assertIsNone(pending_card(o.state, fixture.CHAT, fixture.THREAD))
        self.assertEqual(o.count(), 1)

    def test_prior_wait_and_delivered_closeout_finish_once_without_enabling_new_pairs(self):
        o = self.o
        with patch.object(caps, "PAIRED_HANDOFF_WRITES", True):
            o.card()
            o.click(1, first=True)
            o.click(-1)
        o.restart()
        msg = o.variant_message("Chosen input")
        self.assertTrue(o.variant(msg))
        self.assertEqual(o.count(), 2)
        self.assertNotIn(msg.text, o.complete("codex", REPORT).payload_text)
        o.restart()
        o.check_success("claude", msg.text)

    def test_inherited_variant_does_not_fall_through_on_disable_or_damaged_choice(self):
        from dataclasses import replace

        o = self.o
        with patch.object(caps, "PAIRED_HANDOFF_WRITES", True):
            o.card()
            o.click(1, first=True)
            o.click(-1)
        o.restart()
        config = o.service.config
        o.service.config = replace(config, session_handoff=False)
        # Neither a delayed older update nor material that cannot answer
        # the question may disarm the protection for the next plain text.
        self.assertIsNone(o.variant(o.variant_message("Earlier", o.card_id - 1)))
        self.assertEqual(pending_card(o.state, fixture.CHAT, fixture.THREAD), o.card_id)
        self.assertIsNone(o.variant(o.variant_message("", 699), plain_text=False))
        self.assertEqual(pending_card(o.state, fixture.CHAT, fixture.THREAD), o.card_id)
        self.assertTrue(o.variant(o.variant_message("Never route to the primary")))
        self.assertEqual(pending_card(o.state, fixture.CHAT, fixture.THREAD), o.card_id)
        o.service.config = config
        with o.state._connection:
            o.state._connection.execute(
                "DELETE FROM runtime_checkpoints WHERE checkpoint_key GLOB 'pair-choice:*'"
            )
        self.assertTrue(o.variant(o.variant_message("Still private", 701)))
        self.assertEqual(pending_card(o.state, fixture.CHAT, fixture.THREAD), o.card_id)
        self.assertEqual(o.count(), 1)

    def test_control_queued_by_a_previous_writer_sends_only_a_notice(self):
        o = self.o
        with patch.object(caps, "PAIRED_HANDOFF_WRITES", True):
            o.legacy_card(deliver=False)
        o.deliver("claude")
        self.assertIn("откат", o.hub.sent[-1][-1])
        self.assertIsNone(o.hub.markups[-1])
