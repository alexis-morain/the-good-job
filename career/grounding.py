"""« Rien d'inventé » (plans/2026-11-29-cv-sur-mesure.md, D8): checks, made by code, that a text written by Claude
carries no fact absent from its sources. Two strengths:

- `rephrasing_ok` for a CV line reworded from one achievement: every word of weight must come from the achievement
  (same stem) or from a short list of action words; every number must be one of the achievement's.
- `prose_ok` for a letter or a form answer, freer: numbers, names (a capital inside a sentence), acronyms and
  diploma words must all come from the sources.

Both err on the side of refusing: a refused line falls back to the person's own text, a refused letter is not shown.
"""
import re
import unicodedata

WORD = re.compile(r"[^\W\d_]+")
NUMBER = re.compile(r"\d+(?:[   .,]\d+)*")
# A word starting a sentence: at the start of the text or after an end mark, a colon or a line break.
SENTENCE_START = re.compile(r"(?:^|[.!?:;\n«»\"—–-])\s*$")

STOPWORDS = frozenset("""
les des une sur pour avec dans par aux est sont ces cet cette ses son leur leurs plus tout tous toute toutes
ainsi entre chez sous via que qui dont mais donc car comme aussi tres bien lors puis afin selon depuis pendant
notre nos votre vos mon mes ton tes elle elles ils nous vous
""".split())

# Reformulations that add no fact: what a CV line may say instead of the achievement's own verb.
ACTION_WORDS = frozenset("""
gestion gere geree geres gerer encadrement encadre encadree encadrer coordination coordonne coordonnee coordonner
pilotage pilote pilotee piloter organisation organise organisee organiser suivi suivie suivre conduite conduit
animation anime animee animer realisation realise realisee realiser creation cree creee creer developpement
developpe developpee developper management manage managee supervision supervise supervisee superviser
participation participe contribution contribue conception concu concue preparation prepare preparee
accompagnement accompagne accompagnee mise place equipe equipes responsable responsabilite charge
""".split())

DIPLOMA_WORDS = frozenset("""
master licence licencie bac baccalaureat bts dut but doctorat docteur diplome diplomee diplomes titulaire
ingenieur ingenieure certifie certifiee certification certificat habilitation habilite habilitee mba cap
""".split())

NUMBER_WORDS = frozenset("""
deux trois quatre cinq six sept huit neuf dix onze douze treize quatorze quinze seize vingt trente quarante
cinquante soixante cent cents mille million millions
""".split())

# Capitalised words a letter may carry anywhere: salutations and their like.
LETTER_WORDS = frozenset("madame monsieur bonjour cordialement".split())


def fold(text):
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(char for char in text if not unicodedata.combining(char))


def stem(word):
    word = fold(word)
    if len(word) > 3 and word[-1] in "sx":
        word = word[:-1]
    return word[:6]


def _numbers(text):
    return {re.sub(r"[   ]", "", found).replace(",", ".") for found in NUMBER.findall(text)}


def _stems(texts):
    return {stem(word) for text in texts for word in WORD.findall(text)}


def _numbers_ok(text, sources):
    allowed = set().union(*(_numbers(source) for source in sources))
    return _numbers(text) <= allowed


def _listed_words_ok(text, words, source_stems):
    return all(stem(word) in source_stems for word in WORD.findall(text) if fold(word) in words)


def rephrasing_ok(text, source):
    """`text` says nothing that `source` (one achievement, as the person typed it) does not."""
    if not _numbers_ok(text, [source]):
        return False
    source_stems = _stems([source])
    for word in WORD.findall(text):
        folded = fold(word)
        if len(folded) < 3 or folded in STOPWORDS or folded in ACTION_WORDS:
            continue
        if stem(word) not in source_stems:
            return False
    return True


def prose_ok(text, sources):
    """`text` (a letter, a form answer) carries no number, name, acronym or diploma absent from `sources`."""
    if not _numbers_ok(text, sources):
        return False
    source_stems = _stems(sources)
    if not _listed_words_ok(text, DIPLOMA_WORDS | NUMBER_WORDS, source_stems):
        return False
    for found in WORD.finditer(text):
        word = found.group()
        if not word[0].isupper() or fold(word) in LETTER_WORDS:
            continue
        acronym = len(word) > 1 and word.isupper()
        if not acronym and SENTENCE_START.search(text[:found.start()]):
            continue
        if stem(word) not in source_stems:
            return False
    return True
