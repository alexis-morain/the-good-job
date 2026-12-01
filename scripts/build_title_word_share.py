#!/usr/bin/env python3
"""Builds jobs/data/title-word-share.json.gz, the share of the offer titles that hold each word.

    DJANGO_DEBUG=1 DATABASE_PATH=<database> python3 scripts/build_title_word_share.py [--dry-run]

Run it once, on the titles of the production database BEFORE the vocabulary filter cuts the collection (plan of
01/12, decision 4): the file says how common a word is among all job titles, and jobs.vocabulary cuts the common
ones from the title filter. Never run it again on a database the filter has already thinned out: the words of the
vocabulary would look more common than they are and be cut one by one. A new run is worth it only on a database
that was read whole (the measure of the plan was 97 840 titles of the 01/12).

The file maps a word (folded, 4 letters or more or a short job word, see jobs.vocabulary.words_of) to the share of
the titles holding it, from 0.0005 (MIN_SHARE) up. A word that is absent is rarer than that: it counts as rare.
The shares are frequencies of words, no personal data: the file is committed with the code.
"""
import gzip
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOC = __doc__


def write(path, shares):
    with gzip.open(path, "wt", encoding="utf-8") as out:
        json.dump(shares, out, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def main(argv):
    sys.path.insert(0, str(ROOT))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    import django
    django.setup()
    from jobs import vocabulary
    from jobs.models import JobOffer

    titles = JobOffer.objects.values_list("title", flat=True).iterator(chunk_size=5000)
    shares = vocabulary.word_shares(titles)
    total = JobOffer.objects.count()
    print(f"{total} titres, {len(shares)} mots à {vocabulary.MIN_SHARE:.2%} et plus des titres.")
    if "--dry-run" in argv:
        print("Essai à blanc : rien n’est écrit.")
        return 0
    write(vocabulary.TABLE, shares)
    print(f"Écrit : {vocabulary.TABLE} ({vocabulary.TABLE.stat().st_size} octets).")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
