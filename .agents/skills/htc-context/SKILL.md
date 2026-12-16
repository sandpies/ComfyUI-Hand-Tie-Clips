---
name: htc-context
description: Use when tracing, changing, verifying or resuming ComfyUI-Hand-Tie-Clips node development. Keep source inspection and cross-session handoffs small. Skip unrelated ComfyUI and creative prompt work.
---

# Recover only the task context

Follow AGENTS.md and the applicable CLAUDE.md sections. Record the Git baseline before edits. Treat memory as a hint and verify against the current checkout.

For resumed work, use htc_serena list_memories and read only the matching htc topic. If unavailable, check the matching local/checkpoints entry or audit report. Never load an entire session history.

Locate the node ID or display name with scoped rg. For Python, use find_symbol with relative_path, include_body=false and depth=1 to locate methods. Fetch just the relevant method or a bounded rg excerpt. Use find_referencing_symbols for callers and rg for dynamic registration, workflow keys and JS bindings. If Serena is missing or indexing fails, continue with scoped rg. For JS use rg directly.

Run the applicable checks per CLAUDE.md section 4. Keep only failures and the final verdict in context. Put long diagnostics in audit/. Distinguish offline results from observed ComfyUI behavior.

When there is useful continuity to save, use write_memory for a short htc/<topic> note after verification. Check the existing note first and preserve unresolved work. Include branch, commit, relevant file and symbol, verified result and outstanding runtime check. Keep it under 150 words. Exclude secrets, user media, prompts, raw logs and transient instructions. Follow repository checkpoint and Git rules independently.
