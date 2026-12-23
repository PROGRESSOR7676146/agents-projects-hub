# ADR 0144. Bounded copies of large Claude images

Accepted for source implementation, 2026-12-23. Amends the input selection in
[ADR 0066](0066-verified-claude-image-input.md) and
[ADR 0102](0102-claude-host-images.md).

## Why

Telegram accepts larger originals than a single verified Claude frame can carry.
Raising byte caps also increases base64 expansion and the size of the processed
receipt. Always shrinking screenshots to a fixed width can destroy small text.
A large first image can also crowd out the rest of an album.

## Decision

For an already enabled Claude image channel, budget the eligible PNG/JPEG
positions together before encoding. Reserve smaller originals first, then share
the remaining 4 MiB equally among larger positions, capped at 2 MiB each.
Preserve material order. A fitting input keeps its exact bytes, with the existing
native validation. Only an over-budget input enters the converter. Keep shares
fixed even if a part fails. This can leave bytes unused or exclude an animated
image that would have fit alone. A second pass would repeat expensive work and
make selection depend on earlier conversion failures.

The worker reads each original once through the existing bounded snapshot
verification. A bad path, digest, length or signature stops preparation. Keep
the original in the private spool until ordinary consumption and cleanup.
Materialize the original in the job directory for a supplied image. Only the
provider frame uses the derived bytes and their own digest. Record changed
positions in the prompt and the existing journaled result notice. Unsupported
or failed copies get an explicit unavailability reason. Recovery uses the saved
notice without recomputing any image or invoking Claude.

The worker runs Pillow in a short-lived isolated-mode Python process with
empty environment, byte pipes, a 512 MiB address-space limit, four CPU seconds
and a six-second wall deadline per conversion. This bounds decoder failures.
Lease renewal covers preparation. Check for a covering stop between images
and after preparation, before creating the native session binding. A stop can
wait for the current conversion. Report bounded failure categories only.
The child runs under the same UID and provides no hostile-code isolation.
It accepts only matching single-frame inputs up to 20 million pixels with
neither dimension above 16,384. Apply EXIF orientation and omit metadata.
Scale 16-bit grayscale through its full range and refuse unsupported grayscale
transparency. Treat fully opaque alpha channels as opaque. Start at up to
2,048 pixels on the long edge. Try lossless PNG first for PNG
sources, retain transparency in PNG, and try successively lower JPEG qualities
for opaque images before reducing resolution. Resample from the oriented source
each time. The converter has no authority to select a path, session or tool.

The original image opt-in and profile combinations, frame and receipt limits,
process owner, stop checks, session binding, uncertainty and no-replay policy
stay in force. A receipt confirms processed blocks. It cannot certify readability
or comprehension. No state migration or new configuration is needed.

## Evidence and closure

See the [offline checks](../testing/CLAUDE_NATIVE_IMAGES.md#oversized-inputs)
and the [installation backlog](../operations/STABILIZATION_PLAN.md#live-acceptance-backlog).
Keep live acceptance separate. Revisit the budget if supported native limits
change or real screenshots lose necessary detail.
