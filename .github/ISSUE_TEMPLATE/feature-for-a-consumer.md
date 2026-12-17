---
name: Feature for a consumer
about: Something another program (like the shell) or the user needs from focus
labels: enhancement
---

**For:** <who will use this, e.g. the Quickshell desktop shell>

## Who is asking and why
<What the reader does today, what the user now wants, and why focus has to
change to give it to them.>

How you build it is up to you: the command names, the request shape, where
values are stored, the limits, the tests, and anything else. Keep this
project's own design and safety rules. If one of the needs below conflicts
with them, follow the project's rules and say so in your report.

## What they need
1. **<need>:** <detail>
2. **<need>:** <detail>
3. **Nothing breaks for what runs now:** existing status keys, commands and
   exit codes keep working as they are; new things are additions.

## What to send back: a report for <who>
When the work is merged and installed, post the report as a **comment on
this issue**, then close the issue. Put the whole report in the comment, not
only a link to a file; a copy in the repo's docs is fine too. Write it so
someone who hasn't read this project's code can use the feature. Include:
- the commit hash(es) and the pull request, if there is one
- the exact command(s) to run, with examples and their output
- every new status key: its type, meaning, and value in each special state
  (off, during a calendar lock, when the service is unavailable)
- exit codes, and which of them are safe to retry
- edge cases: <list the ones that matter for this feature>
- anything you decided differently from what's asked above, and why
- how to test it without changing the user's real system, if there's a way
