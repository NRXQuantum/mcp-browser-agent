## What / why
## Security review (required for tools, auth, policy or browser changes)
- [ ] Deny-by-default preserved; new tool is opt-in with risk, scope and security note
- [ ] No new path/shell/network primitive reachable by the agent without a guard
- [ ] Page-derived output is wrapped as untrusted; secrets are not logged
- [ ] Tests added (`pytest` green); `docs/TOOLS.md` regenerated
