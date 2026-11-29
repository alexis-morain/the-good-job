"""The offers collected before 0016 get their type, as jobs.collect._offer_type would have given it: a mission for a
FREELANCE contract or a freelance source of the actor, a job for any other known contract, nothing when nothing says.
Freelance-Informatique is an intermediary (BROKER_SOURCES). Offers that already have a type are left alone."""
from django.db import migrations

# The actor's sources whose source_type is "freelance" (actor at ACTOR_REF 2c9f874).
FREELANCE_SOURCES = ("freelance_informatique", "codeur", "collective")
BROKER_SOURCES = ("freelance_informatique",)


def forwards(apps, schema_editor):
    Offer = apps.get_model("jobs", "JobOffer")
    untyped = Offer.objects.filter(offer_type="")
    missions = untyped.filter(contract_type="FREELANCE") | untyped.filter(source__actor_source__in=FREELANCE_SOURCES)
    broker_ids = list(missions.filter(source__actor_source__in=BROKER_SOURCES, intermediary="")
                      .values_list("pk", flat=True))
    mission_ids = list(missions.values_list("pk", flat=True))
    Offer.objects.filter(pk__in=mission_ids).update(offer_type="mission")
    Offer.objects.filter(pk__in=broker_ids).update(intermediary="intermediary")
    (Offer.objects.filter(offer_type="").exclude(contract_type="").exclude(contract_type="AUTRE")
     .update(offer_type="job"))


class Migration(migrations.Migration):
    dependencies = [("jobs", "0016_mission")]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
