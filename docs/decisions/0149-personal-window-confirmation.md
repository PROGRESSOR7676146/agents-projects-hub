# ADR 0149 — Independent confirmation of an attended personal window

Source contract, 2026-12-24. Extends [ADR 0143](0143-personal-chats.md).
Activation still requires a qualified external observer and archive.

An accepted inventory is available to the archive before ingress reopens.
The supervisor may then lose its response after recording closure. Removing
the archive hold in the same step used to let the next installer enter before
an independent observer could read the result. A private flag understood by
one observer would leave older installers unaware of the pending operation.

Keep the existing archive hold continuously through independent readback.
Stage closure in the hold itself. The separately qualified observer verifies
the original pair, sealed archive decision and reader cohort after reopening.
It commits a single durable decision keyed by operation, checks it through
the same reader as writer admission and only then removes the hold. A lost
acknowledgement cannot require another install, archive submission, release
of polling barriers or external closure. A held, recorded decision permits
only rechecking the original operation before retiring that hold.

Both terminal journal paths carry the operation, generation and reservation
digest. The common writer gate checks the corresponding private receipt
even if the hold is missing. A cancellation before opening a new window
keeps the original journal and uses the native hold and operation receipt.
Read-only archive capture continues through its existing exception. Generic
archive resolution and administrative supersession cannot authorize a
personal transition. Old tooling can see the hold but cannot supervise or
recover these windows. Never mix tool versions during a transition.
Exclude all older administrative commands, including `supersede` from
earlier releases. They can remove a hold without checking its type.
A compatible rescue runtime does not qualify its installer or utilities.

The deployer keeps a small standalone receipt reader beside its existing
nightly admission check so recovery kits need no new import. Observation,
locking around external calls and commit belong to the separate confirmation
module. Revisit extracting both readers together when the sealed kit changes
its dependency inventory. Keep the deploy lock out of archive calls.

The [procedure](../operations/PERSONAL_CHATS.md#independent-confirmation)
defines the interface, evidence and recovery boundary. A callable interface
cannot prove the independence of the calling process. The host must pin and
supervise it. The archive owner must separately enforce exclusion of late
writers. Synthetic tests cannot establish either property on an installation.
