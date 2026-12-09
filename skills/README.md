# skills/

Put your existing skills here, one folder per skill:

```
skills/
  repo-conventions/
    SKILL.md            <- required (YAML frontmatter: name, description; then the instructions)
    references/...      <- optional extra files the skill points to
```

Copy them from `~/.claude/skills/<name>/` or a project's `.claude/skills/<name>/`, then turn them on in `.env`:

```
AGENT_CODER_SKILLS=["repo-conventions"]      # who follows it: analyst, coder, judge
AGENT_ANALYST_SKILLS=["repo-conventions"]
AGENT_JUDGE_SKILLS=["review-checklist"]
AGENT_SKILLS_MODE=inject                     # or native
```

| Skill kind | Good fit for |
|---|---|
| Coding standards, framework conventions | coder, analyst |
| Architecture / domain knowledge of the repo | analyst |
| Review checklist, definition of done | judge |

**inject** appends the skill text to the system prompt: simple and predictable, best for a few short skills.
**native** copies the folder into the run's private copy and lets Claude load it on demand (the SDK's `skills=[...]`
option): better for many or large skills. The judge always uses inject (it has no tools).

Not supported: skills that run scripts, Bash or network calls. The agents have no such tools (by design).
Review every skill before copying it: no absolute paths, no secrets.

`example-conventions/` is a sample and is not enabled by default.

## Quick start
1. `cp -r ~/.claude/skills/<name> skills/`
2. In `.env`: `AGENT_CODER_SKILLS=["<name>"]` (and/or ANALYST / JUDGE)
3. Restart the server. A wrong skill name raises a SkillError.
