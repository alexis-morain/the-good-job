"""The PDFs of a CV and a letter for one offer (plans/2026-11-29-cv-sur-mesure.md, D11), made on the fly, never stored.

fpdf2 with the PDF's standard fonts (Helvetica, not embedded): real text that any reader and any ATS reads, one
column, bold headings, no table, no image. Those fonts cover cp1252 only: `printable` replaces the few characters
outside it or drops them.
"""
from fpdf import FPDF

ENCODING = "windows-1252"
REPLACEMENTS = str.maketrans({"→": "->", "≥": ">=", "≤": "<=", "≈": "~", "✓": "", "ᵉ": "e", "ʳ": "r", "ᵈ": "d",
                              "‐": "-", "‑": "-", " ": " ", " ": " ", " ": " ", "\t": " "})
INK = (20, 20, 20)
MUTED = (90, 90, 90)
LINE = (190, 190, 190)


def printable(text):
    text = text.translate(REPLACEMENTS)
    kept = []
    for char in text:
        try:
            char.encode(ENCODING)
        except UnicodeEncodeError:
            continue
        kept.append(char)
    return "".join(kept)


class _Document(FPDF):
    def __init__(self, title, author):
        super().__init__(format="A4")
        self.core_fonts_encoding = ENCODING
        self.set_margins(18, 16, 18)
        self.set_auto_page_break(True, margin=16)
        self.set_title(printable(title))
        if author:
            self.set_author(printable(author))
        self.set_creator("The Good Job")
        self.add_page()

    def write_line(self, text, size=10.5, style="", color=INK, height=None, after=0):
        if not text:
            return
        self.set_font("helvetica", style, size)
        self.set_text_color(*color)
        self.multi_cell(0, height or size * 0.5, printable(text), new_x="LMARGIN", new_y="NEXT")
        if after:
            self.ln(after)

    def heading(self, text):
        self.ln(3)
        self.write_line(text, size=12, style="B")
        self.set_draw_color(*LINE)
        self.line(self.l_margin, self.get_y() + 0.5, self.w - self.r_margin, self.get_y() + 0.5)
        self.ln(2.5)

    def bullet(self, text):
        self.set_font("helvetica", "", 10.5)
        self.set_text_color(*INK)
        self.set_x(self.l_margin + 3)
        self.multi_cell(0, 5.2, printable(f"• {text}"), new_x="LMARGIN", new_y="NEXT")

    def identity(self, identity):
        self.write_line(identity.get("name", ""), size=18, style="B", height=9)
        contact = " · ".join(identity.get(name, "") for name in ("city", "phone", "email", "link")
                             if identity.get(name, ""))
        self.write_line(contact, size=10, color=MUTED, after=2)

    def bytes(self):
        return bytes(self.output())


def _period(experience):
    dates = " - ".join(part for part in (experience["start"], experience["end"]) if part)
    return ", ".join(part for part in (dates, experience["place"]) if part)


def cv_pdf(cv):
    """The PDF of a CV built by career.tailor.build."""
    document = _Document(f"CV, {cv['title']}", cv["identity"].get("name", ""))
    document.identity(cv["identity"])
    document.write_line(cv["title"], size=13, style="B", height=7, after=1)
    document.write_line(cv["accroche"], after=1)
    if cv["experiences"]:
        document.heading("Expériences")
        for experience in cv["experiences"]:
            document.write_line(", ".join(part for part in (experience["title"], experience["employer"]) if part),
                                size=11, style="B", height=5.8)
            document.write_line(_period(experience), size=10, color=MUTED, height=5)
            for achievement in experience["achievements"]:
                document.bullet(achievement)
            document.ln(2.5)
    if cv["skills"]:
        document.heading("Compétences")
        document.write_line(" · ".join(cv["skills"]), height=5.4)
    if cv["education"]:
        document.heading("Formations")
        for item in cv["education"]:
            document.write_line(", ".join(part for part in (item["title"], item["school"], item["year"]) if part),
                                height=5.4)
    if cv["languages"]:
        document.heading("Langues")
        document.write_line(" · ".join(cv["languages"]), height=5.4)
    return document.bytes()


def letter_pdf(identity, subject, body):
    """The PDF of a letter: the person's details, the subject, then their text as they left it."""
    document = _Document(f"Lettre, {subject}", identity.get("name", ""))
    document.identity(identity)
    document.ln(6)
    document.write_line(f"Objet : {subject}", style="B", height=5.6, after=4)
    for paragraph in body.split("\n"):
        if paragraph.strip():
            document.write_line(paragraph, size=11, height=5.8)
        else:
            document.ln(4)
    if identity.get("name"):
        document.ln(6)
        document.write_line(identity["name"], size=11, height=5.8)
    return document.bytes()
