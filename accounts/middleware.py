"""The forced stop at the OpenRouter connection (plan 2026-10-27, decisions 3.6 and 3.8).

Under the api engine, a signed-in person without a key goes to the connection screen instead of the CV screen and
what follows (the summary, the end, « À trier », « Mes offres », « Ma recherche »): the criteria screens come first
(onboarding.flow.open_without_key, plan 2026-12-15 point 1), since only the CV and the summary call Claude on the
person's key. Only those two apps are gated: the accounts app (sign-in, sign-out,
unsubscribing, legal pages, the tutorial, the OpenRouter views), the admin and the health check never are, nor the few
« Mes données » pages below: a person who does not want to connect must still see what is kept, leave or delete the
account.
"""
from django.shortcuts import redirect

from accounts import openrouter
from accounts.models import Profile

GATED_APPS = {"onboarding", "matching"}
OPEN = {"onboarding:my_data", "onboarding:my_data_cv_delete", "onboarding:resubscribe", "onboarding:delete_account"}


class RequireOpenRouter:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = request.resolver_match
        if (match is None or match.namespace not in GATED_APPS or match.view_name in OPEN
                or not request.user.is_authenticated or not openrouter.must_connect(request.user)):
            return None
        from onboarding import flow  # the onboarding app builds on accounts: imported here, not at module level

        if match.namespace == "onboarding":
            profile = Profile.objects.filter(user_id=request.user.pk).first()
            if flow.open_without_key(match.view_name, match.kwargs, profile):
                return None
        return redirect("accounts:openrouter_connect")
