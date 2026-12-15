"""Names of OnboardingEvent rows, in one place."""

CODE_REQUESTED = "code_requested"
CODE_ENTERED = "code_entered"
LINK_USED = "link_used"
# One CV analysis started (onboarding/cv.py), failures included: the daily limits count these.
CV_PARSED = "cv_parsed"
# The summary (onboarding/summary.py): written, rewritten after a correction, or not written (details: error class).
# One summary call started (generation or correction), failures included: the daily limits count these.
SUMMARY_REQUESTED = "summary_requested"
SUMMARY_GENERATED = "summary_generated"
SUMMARY_CORRECTED = "summary_corrected"
SUMMARY_FAILED = "summary_failed"

# The end of the questionnaire (onboarding/finish.py) and the single reminder (onboarding/reminder.py).
ONBOARDING_COMPLETED = "onboarding_completed"
WELCOME_SENT = "welcome_sent"
REMINDER_SENT = "reminder_sent"
# The one-off mail « connectez OpenRouter » sent by `manage.py inviter_openrouter`, once per account.
OPENROUTER_INVITED = "openrouter_invited"
# « Ma recherche » offered to remove a filter the verdicts keep refusing (matching/suggestions.py); details: category.
SUGGESTION_ACCEPTED = "suggestion_accepted"
SUGGESTION_DISMISSED = "suggestion_dismissed"


def step(slug):
    """A questionnaire screen validated (onboarding/flow.py), logged on every validation, edits included."""
    return f"step:{slug}"
