"""Release, rollback and offline rehearsal gates before publishing a card."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from unittest.mock import Mock, patch

from scripts import hub_attended as admission
from scripts import hub_attended_prepare as prep
from scripts import hub_deploy as deploy
from tests.test_hub_deploy import WindowFixture


class PrepareTests(WindowFixture):
    def test_qualified_offer_has_no_owner_deadline(self):
        publisher, host = Mock(), Mock(refused_plans=(), embedded_claude=None)
        publisher.latest.return_value = ("v2.0.0", self.new_sha)
        host.review.return_value = True
        with (
            patch.object(prep, "stage_latest", return_value=(self.plan, None)),
            patch.object(prep, "Publisher", return_value=publisher),
        ):
            _, offer, _ = prep.qualify(self.install, self.input, host)
        self.assertTrue(offer.valid(offer.ready_at + 30 * 86400))
        self.assertFalse(offer.valid(offer.ready_at - 1))
        with patch.object(prep, "Publisher", return_value=publisher):
            prep.recheck_latest(self.install, offer)
            publisher.latest.return_value = ("v2.0.1", "e" * 40)
            with self.assertRaisesRegex(deploy.Refused, "release changed"):
                prep.recheck_latest(self.install, offer)
            publisher.latest.return_value = (offer.tag, "d" * 40)
            with self.assertRaisesRegex(deploy.Refused, "release changed"):
                prep.recheck_latest(self.install, offer)

    def test_forward_requires_pinned_matching_pair_and_unchanged_rollback(self):
        old = self.prepare_forward()
        new = deploy.prepare_stage(
            self.install, old, "v2.0.0", self.runner, rollback_release="v3.0.0"
        )
        directory = deploy.create_plan(self.install, old, new, self.runner)
        plan = deploy.verify_saved_plan(directory)
        now = int(time.time())
        offer = admission.InstallOffer(
            "v2.0.0",
            self.old_sha,
            self.new_sha,
            deploy.bind_plan(plan)["sha256"],
            now - 1,
        )
        args = directory, offer, self.db, self.hub
        with self.assertRaises(deploy.Refused):
            admission.check_plan(*args)
        pair = admission.MigrationPair(
            offer.plan_sha256,
            "d" * 40,
            plan["rollback_wheel_sha256"],
            deploy._asset_catalog_digest(Path(plan["rollback_wheel"]).parent),
        )
        admission.check_plan(*args, pair=pair)
        Path(plan["rollback_wheel"]).write_bytes(b"replaced")
        with self.assertRaises(deploy.Refused):
            admission.check_plan(*args, pair=pair)

    def test_pair_matches_pinned_receipt_and_current_publication(self):
        publisher = Mock()
        candidate = dict(
            repository="example/project",
            tag="v2.0.0",
            git_sha=self.new_sha,
            catalog_sha256="a" * 64,
        )
        rollback = dict(
            repository="example/project", tag="v1.5.0", git_sha="d" * 40, catalog_sha256="b" * 64
        )
        publisher.catalog.return_value = rollback
        receipt = dict(
            format=1,
            attended_only=True,
            base=self.old_sha,
            schema_max=8,
            synthetic_rehearsal=True,
            releases=dict(
                candidate=dict(candidate, wheel_sha256="1" * 64, directory="candidate"),
                rollback=dict(rollback, wheel_sha256="2" * 64, directory="rollback"),
            ),
        )
        data = json.dumps(receipt).encode()
        digest = hashlib.sha256(data).hexdigest()
        args = self.old_sha, candidate, "1" * 64, 8, publisher, self.plan
        self.assertEqual(prep.verify_pair((data, digest), *args)["tag"], "v1.5.0")
        for bad in (None, (data, "0" * 64), (data + b" ", digest)):
            with self.assertRaises(deploy.Refused):
                prep.verify_pair(bad, *args)
        publisher.catalog.return_value = dict(rollback, git_sha="e" * 40)
        with self.assertRaises(deploy.Refused):
            prep.verify_pair((data, digest), *args)

    def test_unqualified_or_changed_publisher_never_returns_offer(self):
        plan = deploy.verify_saved_plan(self.plan)
        publisher = Mock()
        publisher.latest.side_effect = [("v2.0.0", self.new_sha), ("v2.0.1", "e" * 40)]
        host = Mock(refused_plans=(), embedded_claude=None)
        host.review.return_value = True
        with (
            patch.object(prep, "stage_latest", return_value=(self.plan, None)),
            patch.object(prep, "Publisher", return_value=publisher),
        ):
            with self.assertRaisesRegex(deploy.Refused, "newest"):
                prep.qualify(self.install, self.input, host)
        publisher.latest.side_effect = None
        publisher.latest.return_value = ("v2.0.0", self.new_sha)
        host.review.return_value = False
        with (
            patch.object(prep, "stage_latest", return_value=(self.plan, None)),
            patch.object(prep, "Publisher", return_value=publisher),
        ):
            with self.assertRaisesRegex(deploy.Refused, "rehearsal"):
                prep.qualify(plan["installation"], self.input, host)

    def test_latest_ordinary_uses_verified_assets_and_rehearsed_previous_runtime(self):
        old = deploy.discover_installation(self.install, self.runner, lambda *_: True, lambda _: 0)
        previous = deploy.verify_assets(self.assets / "v1.0.0", "v1.0.0")[1]
        info, wheel = deploy.verify_assets(self.assets / "v2.0.0", "v2.0.0")
        publisher, host = Mock(), Mock(refused_plans=(), embedded_claude=None)
        publisher.latest.return_value = ("v2.0.0", self.new_sha)
        host.review.return_value = True
        rehearsal = Mock(
            durable_work_preserved=True,
            manifest_verified=True,
            rollback_pointer_restored=True,
            schema_after_rollout=7,
            schema_after_rollback=7,
        )
        rehearsal.active_release.git_sha = self.new_sha
        rehearsal.active_release.sha256 = hashlib.sha256(wheel.read_bytes()).hexdigest()
        rehearsal.rollback_release.git_sha = self.old_sha
        rehearsal.rollback_release.sha256 = hashlib.sha256(previous.read_bytes()).hexdigest()
        with (
            patch.object(prep, "_baseline", return_value=(old, previous, 7, "window")),
            patch.object(prep, "Publisher", return_value=publisher),
            patch.object(prep, "verified_assets", return_value=(info, wheel)),
            patch.object(prep, "run_release_dry_run", return_value=rehearsal) as run,
        ):
            directory, offer, pair = prep.qualify(self.install, self.input, host, run=self.runner)
            self.assertIsNone(pair)
            self.assertEqual(offer.target_sha, self.new_sha)
            run.assert_called_once_with(wheel, previous, same_schema=True)
            host.review.assert_called_once_with(directory, offer.plan_sha256)
            admission.check_plan(directory, offer, self.db, self.hub)
            # A reconciled refusal has exactly one successor. Rebuilding either
            # generation gives the same digest, so its own fence remains effective.
            host.refused_plans = (offer.plan_sha256,)
            successor, next_offer, _ = prep.qualify(self.install, self.input, host, run=self.runner)
            self.assertNotEqual(next_offer.plan_sha256, offer.plan_sha256)
            saved = deploy.verify_saved_plan(successor)
            self.assertEqual(saved.pop("after_refusal"), offer.plan_sha256)
            self.assertEqual(saved, deploy.verify_saved_plan(directory))
            admission.check_plan(successor, next_offer, self.db, self.hub)
            with self.assertRaisesRegex(deploy.Refused, "different attended plan"):
                admission.check_plan(successor, offer, self.db, self.hub)
            _, same, _ = prep.qualify(self.install, self.input, host, run=self.runner)
            self.assertEqual(same.plan_sha256, next_offer.plan_sha256)
            host.refused_plans += (next_offer.plan_sha256,)
            _, third, _ = prep.qualify(self.install, self.input, host, run=self.runner)
            self.assertNotIn(third.plan_sha256, host.refused_plans)
            for bad in [(next_offer.plan_sha256,), (offer.plan_sha256,) * 2, ("0" * 64,)]:
                host.refused_plans = bad
                with self.assertRaisesRegex(deploy.Refused, "refused plan"):
                    prep.qualify(self.install, self.input, host, run=self.runner)
            host.review.reset_mock()
            rehearsal.rollback_pointer_restored = False
            with self.assertRaisesRegex(deploy.Refused, "temporary rollback"):
                prep.qualify(self.install, self.input, host, run=self.runner)
            host.review.assert_not_called()

    def test_forward_publications_reach_only_their_bound_plan(self):
        old = self.prepare_forward()
        previous = deploy.verify_assets(self.assets / "v1.0.0", "v1.0.0")[1]
        assets = {tag: deploy.verify_assets(self.assets / tag, tag) for tag in ("v2.0.0", "v3.0.0")}

        def catalog(tag, revision, ops):
            return {
                "tag": tag,
                "git_sha": revision,
                "catalog_sha256": deploy._asset_catalog_digest(assets[tag][1].parent),
            }

        publisher, host = Mock(), Mock(refused_plans=(), embedded_claude=None)
        publisher.latest.return_value = ("v2.0.0", self.new_sha)
        publisher.catalog.side_effect = catalog
        host.review.return_value = True

        def role(tag, sha):
            return dict(
                catalog(tag, sha, self.plan),
                wheel_sha256=hashlib.sha256(assets[tag][1].read_bytes()).hexdigest(),
            )

        pair = dict(candidate=role("v2.0.0", self.new_sha), rollback=role("v3.0.0", "d" * 40))
        data = json.dumps(
            dict(
                format=1,
                base=self.old_sha,
                schema_max=8,
                attended_only=True,
                synthetic_rehearsal=True,
                releases=pair,
            )
        ).encode()
        host.pair.return_value = (data, hashlib.sha256(data).hexdigest())
        report = Mock(
            durable_work_preserved=True,
            manifest_verified=True,
            rollback_pointer_restored=True,
            schema_after_rollout=8,
            schema_after_rollback=8,
        )
        for item, name in (
            (report.active_release, "candidate"),
            (report.rollback_release, "rollback"),
        ):
            item.git_sha = pair[name]["git_sha"]
            item.sha256 = pair[name]["wheel_sha256"]
        with (
            patch.object(prep, "_baseline", return_value=(old, previous, 7, "window")),
            patch.object(prep, "Publisher", return_value=publisher),
            patch.object(
                prep,
                "verified_assets",
                side_effect=lambda inst, proof, runner: assets[proof["tag"]],
            ),
            patch.object(prep, "run_release_dry_run", return_value=report) as rehearse,
        ):
            directory, offer, binding = prep.qualify(
                self.install, self.input, host, run=self.runner
            )
            host.pair.assert_called_once_with(self.new_sha)
            rehearse.assert_called_once_with(
                assets["v2.0.0"][1], assets["v3.0.0"][1], same_schema=False
            )
            self.assertIsNotNone(binding)
            admission.check_plan(directory, offer, self.db, self.hub, pair=binding)

            host.refused_plans = (offer.plan_sha256,)
            retry, fresh, new_pair = prep.qualify(self.install, self.input, host, run=self.runner)
            self.assertNotEqual(offer.plan_sha256, fresh.plan_sha256)
            self.assertEqual(
                deploy.verify_saved_plan(retry),
                dict(deploy.verify_saved_plan(directory), after_refusal=offer.plan_sha256),
            )
            admission.check_plan(retry, fresh, self.db, self.hub, pair=new_pair)
            with self.assertRaisesRegex(deploy.Refused, "migration pair"):
                admission.check_plan(retry, fresh, self.db, self.hub, pair=binding)
            with self.assertRaisesRegex(deploy.Refused, "different attended plan"):
                admission.check_plan(retry, offer, self.db, self.hub, pair=binding)
            _, repeated, repeated_pair = prep.qualify(
                self.install, self.input, host, run=self.runner
            )
            self.assertEqual(repeated.plan_sha256, fresh.plan_sha256)
            self.assertEqual(repeated_pair, new_pair)
            self.assertEqual(rehearse.call_count, 3)
            self.assertEqual(host.pair.call_count, 3)
            host.review.reset_mock()
            host.refused_plans = (fresh.plan_sha256,)
            with self.assertRaisesRegex(deploy.Refused, "refused plan"):
                prep.qualify(self.install, self.input, host, run=self.runner)
            host.review.assert_not_called()
