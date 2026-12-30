# UI Design Boundaries

Keep the UI minimal, spacious, and legible. Only the rules below apply — no legacy pixel-matching or old mockup constraints.

## Hard Invariants
- **Active platforms**: Android Main (Jetpack Compose) and retained WebUI. iOS is paused.
- **Touch & Insets**: Interactive controls keep `>= 44dp` minimum touch targets; clip before clickable. Consume real OS system insets once — never draw simulated status bars, notches, or gesture bars.
- **Privacy & Security**: Never persist API keys in plaintext `localStorage` fallback or leak credentials in logs/errors.
- **Truthfulness**: Distinguish real-time queries from scheduled reference times, and separate empty results from transport failures.

## Current Chat & Navigation Layout
- **Welcome / Empty chat**: Keep it calm and spacious (centered avatar, greeting, and optional CR 2026 alias shortcut). Do **not** clutter with example prompt grids.
- **Message order**: Within an assistant reply, render `[Trace / Memory / Thinking] -> [Markdown and interactive cards in model order] -> [Actions + Token]`, sharing one left avatar column without duplicate avatars.
- **AI-curated cards**: Each inline reference inserts its selected tool results in place. Preserve the order when streaming and reopening a reply. Direct actions and older messages without positions show their cards first.
- **Disclaimer**: Place the AI disclaimer (`{assistantName} is AI and can make mistakes...`) at the **bottom of the output stream** (message list footer), not pinned to the composer dock.
- **Editing & Regenerate**: Editing a user message or regenerating an assistant reply overwrites that turn and subsequent turns in-place.
- **Thinking switch**: Per-turn thinking toggle must take effect immediately within the same conversation (including regenerate/edit).
- **Personality & Memory**: Memory page includes an AI-driven style/instruction box that merges edits into `personality.md` instead of blindly appending.
