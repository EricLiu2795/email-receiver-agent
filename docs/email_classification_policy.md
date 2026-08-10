# Email Classification Policy v1

This document is the provider- and model-neutral product policy for email priority
and action detection. It is the source of truth for labeling evaluation data and
for reviewing future classifier behavior. It is not a prompt and does not prescribe
any particular model implementation.

## `requires_action`

Set `requires_action` to `true` when an email creates a meaningful unresolved next
step that the user is responsible for taking. Examples include replying,
confirming, approving, scheduling, accepting or declining, submitting, paying,
providing information, resolving a problem, investigating a security concern,
updating required information, or applying/responding to an opportunity.

Set it to `false` when the message is primarily informational, already completed,
optional, routine, reference-oriented, a status update with no user action, or an
action belonging to someone else. The presence of an important-sounding word is
not sufficient evidence of action.

## Priority

### High

High means the email creates a meaningful unresolved user responsibility or next
step. This includes ordinary administrative responsibilities, not only emergencies:
responses or confirmations, scheduling decisions, deadlines, approvals, payment
problems, security issues requiring attention, delivery/problem states requiring
intervention, required submissions, and opportunities requiring application or
response. These are semantic examples, not keyword rules.

### Medium

Medium means no current user action is required, but the email provides a
substantive, non-routine update to a context in which the user is actively or
materially involved. Possible contexts include an active project, application,
meeting or workstream, meaningful account/security state, or another ongoing
user-specific context.

The distinction is:

```text
no unresolved action + substantive update + active/materially relevant context
→ Medium
```

Medium does not mean “somewhat urgent” and does not mean merely personally
addressed.

### Low

Low means no user action is required and the message is primarily routine,
recurring, broadcast, promotional, optional, generic, completed, or
reference-oriented. Examples include newsletters, recurring digests, weekly
broadcasts, promotions, optional events, routine automated notifications,
completed receipts, generic announcements, and library/reference information.

For the current demo policy, a recurring school, company, or news digest is
generally Low even when it contains potentially interesting opportunities. Future
opportunity extraction, retrieval, personalization, and user preferences are
separate product layers.

## Semantic classification rule

Do not reduce this policy to sender type or keywords. “Meeting,” “weekly,”
“professor,” “project,” or “urgent” do not determine a label by themselves.
Sender and context can provide evidence, but the unresolved responsibility and
active-context principles control the result.

## Error cost

Missing a genuinely actionable email is more costly than surfacing a modest number
of false action alerts. Evaluation and future prompt selection must therefore
track action recall and action false negatives explicitly, rather than optimizing
priority accuracy alone. This preference does not justify marking every uncertain
message actionable.

## Known boundaries

The Medium/Low boundary needs more empirical evaluation. The original development
set contains only four Medium cases, so it is not sufficient as a blind final
benchmark. A newsletter may be Low overall even when it contains a potentially
useful opportunity; extracting that opportunity is out of scope for this
classifier. User-specific priority preferences are also outside taxonomy v1.

## Evaluation sets

`backend/data/classification_evaluation_cases.json` is **Email Classification Dev
Set v1** (26 synthetic cases). It is preserved for regression and debugging, but
has been used for prompt development and must not be treated as an unbiased final
holdout.

`backend/data/classification_holdout_cases_v1.json` is a separate synthetic blind
holdout. Its labels were authored from this policy before any model evaluation and
must not be mixed into default development runs without an explicit choice.

