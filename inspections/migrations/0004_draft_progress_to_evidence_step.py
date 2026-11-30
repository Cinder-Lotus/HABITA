"""Move existing drafts to the six-step meaning of progress (SPEC-E3, section 8.4, migration (b); E3-TA10).

Drafts with progress 3, 4 or 5 (insurance, verdict, unreachable) go back to
2 (elements), so they resume at the new evidence step with every saved value
kept; 0, 1 and 2 keep their meaning. Submitted inspections keep the meaning
of their own form version and are never touched.

Irreversible on purpose: the original 3, 4 or 5 cannot be told apart
afterwards, so there is no reverse operation. The only way back is restoring
the backup taken before applying it (M-3).
"""

from django.db import migrations

ELEMENTS_STEP = 2


def move_drafts_to_evidence_step(apps, schema_editor):
    Inspection = apps.get_model("inspections", "Inspection")
    # QuerySet.update keeps updated_at: this is not an edit by the author.
    Inspection.objects.filter(status="draft", last_completed_step__gt=ELEMENTS_STEP).update(last_completed_step=ELEMENTS_STEP)


class Migration(migrations.Migration):
    dependencies = [
        ("inspections", "0003_inspection_progress_six_steps"),
    ]

    operations = [
        migrations.RunPython(move_drafts_to_evidence_step, elidable=False),
    ]
