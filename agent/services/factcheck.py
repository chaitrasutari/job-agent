"""Plain-code fact check. No AI is involved, so there is nothing to persuade.

It blocks numbers, skills, names, titles, degrees and leadership claims that the
user's confirmed facts do not contain. It cannot catch a true fact used in a
misleading way, which is why the user still reviews the result.
"""
import re
import unicodedata

NUMBER_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen twenty".split())} | {"thirty": 30, "forty": 40, "fifty": 50, "hundred": 100,
                                                     "thousand": 1000, "million": 10**6, "billion": 10**9, "dozen": 12}
VAGUE_AMOUNT = r"\b(?:dozens|hundreds|thousands|millions|billions|double[ds]?|tripled?|halved?|quadrupled?)\b"

# Skills matched whatever their case. "Go", "R" and "C" need their capital letter.
SKILLS = """python java javascript typescript ruby rust scala kotlin swift golang php perl haskell elixir erlang clojure
c++ c# .net objective-c matlab julia sql nosql graphql html css sass react angular vue svelte next.js node.js express
django flask fastapi rails spring laravel kubernetes docker terraform ansible helm jenkins circleci aws azure gcp
lambda ec2 s3 dynamodb bigquery snowflake redshift databricks spark hadoop kafka rabbitmq flink airflow dbt postgres
postgresql mysql mongodb redis elasticsearch cassandra sqlite oracle linux unix bash powershell git tensorflow pytorch
keras scikit-learn pandas numpy llm llms nlp mlops rag langchain hugging-face opencv tableau powerbi looker excel figma
sketch photoshop illustrator salesforce hubspot sap jira confluence agile scrum kanban seo sem ios android flutter
react-native unity unreal webassembly grpc microservices serverless prometheus grafana datadog splunk selenium cypress
playwright jest cuda fpga verilog vhdl autocad solidworks blockchain solidity cybersecurity soc2 hipaa gdpr pci
machine-learning deep-learning computer-vision data-science devops sre""".split()
CASED_SKILLS = ["Go", "R", "C"]
SAME = [{"postgres", "postgresql"}, {"golang", "Go"}, {"llm", "llms"}, {"kubernetes", "k8s"}, {"javascript", "js"},
        {"typescript", "ts"}, {"node.js", "node", "nodejs"}, {"gcp", "google cloud"}, {"aws", "amazon web services"},
        {"machine-learning", "ml"}, {"react", "react.js", "reactjs"}, {"next.js", "nextjs"}]
CLAIMS = {  # claim in the draft -> what the facts must contain
    r"\b(?:led|leads|leading|headed|spearheaded)\b": r"\b(?:led|lead|leads|leading|headed|spearheaded)\b",
    r"\b(?:managed|manages|managing|supervised)\b": r"\b(?:managed?|manages|managing|manager|supervis\w+)\b",
    r"\b(?:mentored|mentoring|coached|coaching)\b": r"\b(?:mentor\w*|coach\w*)\b",
    r"\b(?:founded|co-founded|founder|cofounder)\b": r"\b(?:founded|co-?found\w+|founder)\b",
    r"\b(?:architected|architecting)\b": r"\barchitect\w*\b",
    r"\bpatent(?:s|ed)?\b": r"\bpatent\w*\b",
    r"\b(?:published|publications?)\b": r"\bpublish\w*|\bpublication\w*",
    r"\b(?:award(?:s|ed)?|award-winning|winner)\b": r"\b(?:award\w*|won|winner)\b",
    r"\b(?:certified|certification|certificate)\b": r"\bcertifi\w+\b",
    r"\bexpert(?:ise)?\b": r"\bexpert\w*\b",
    r"\b(?:fluent|native speaker|bilingual)\b": r"\b(?:fluent|native|bilingual)\b",
    r"\b(?:ph\.?\s?d|doctorate)\b": r"\b(?:ph\.?\s?d|doctorate)\b",
    r"\b(?:mba)\b": r"\bmba\b",
    r"\b(?:master'?s|m\.?sc|m\.?eng|m\.?tech)\b": r"\b(?:master'?s?|m\.?sc?|m\.?eng|m\.?tech)\b",
    r"\b(?:bachelor'?s|b\.?sc|b\.?tech|b\.?eng)\b": r"\b(?:bachelor'?s?|b\.?sc?|b\.?tech|b\.?eng?|b\.?a)\b",
    r"\b(?:security clearance|cleared)\b": r"\bclear(?:ance|ed)\b",
}
RANKS = ["senior", "staff", "principal", "lead", "chief", "head", "director", "vp", "vice president", "manager", "cto", "ceo"]
PLAIN_CAPS = set("""I I'm I've I'd I'll Dear Hiring Team Manager Sincerely Regards Best Kind Thank Thanks Hello Hi January February
March April May June July August September October November December Monday Tuesday Wednesday Thursday Friday Saturday
Sunday English API APIs UI UX CV PDF URL HTTP HTTPS REST JSON QA IT HR AI""".split())


def fold(text):
    text = unicodedata.normalize("NFKC", text or "")
    return text.replace("’", "'").replace("‘", "'").replace("‑", "-").replace("–", "-").replace("—", " - ")


def numbers(text):
    """{(value, unit)} for digits and number words. '1.2k' and '1,200' are the same number."""
    out = {}
    text = fold(text)
    spent = re.sub(r"\b(?:c\+\+|c#|s3|ec2|soc ?2|k8s|web3|b2[bc]|h-?1b|p\d{2}|24/7|\d+d\b)", " ", text, flags=re.I)
    for m in re.finditer(r"(?<![\w.])\$?(\d[\d,]*(?:\.\d+)?)\s?(%|percent\b|k\b|m\b|bn?\b|x\b|thousand\b|million\b|billion\b)?", spent, re.I):
        value, unit = float(m[1].replace(",", "")), (m[2] or "").lower()
        scale = {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "b": 1e9, "bn": 1e9, "billion": 1e9}.get(unit, 1)
        out[(value * scale, "%" if unit in ("%", "percent") else "x" if unit == "x" else "")] = m[0].strip()
    bare = re.sub(r"\d[\d,.]*\s?(?:thousand|million|billion)", " ", spent, flags=re.I)
    for m in re.finditer(r"[a-z]+", bare.lower()):
        # "one" and "zero" are ordinary English far more often than claims.
        if m[0] in NUMBER_WORDS and m[0] not in ("one", "zero"):
            out[(float(NUMBER_WORDS[m[0]]), "")] = m[0]
    return out


def skills(text, extra=()):
    text = fold(text)
    low = text.lower()
    found = set()
    for s in [*SKILLS, *extra]:
        body = re.escape(s.lower()).replace(r"\-", r"[\s-]")
        if re.search(rf"(?<![\w+#.]){body}(?![\w+#]|\.\w)", low):
            found.add(s.lower())
    for s in CASED_SKILLS:
        if re.search(rf"(?<![\w+#.&/-]){s}(?![\w+#&'-]|\s(?:to|for|the|ahead|live)\b)", text):
            found.add(s)
    return found


def same_skill(skill, known, known_low):
    if skill in known:
        return True
    return any(skill in group and any(re.search(rf"(?<!\w){re.escape(x.lower())}(?!\w)", known_low)
                                      if x != "Go" else "Go" in known for x in group) for group in SAME)


def names(text):
    """Capitalised or code-like words that do not simply start a sentence."""
    out = set()
    for sentence in re.split(r"(?<=[.!?:;])\s+|\n+", fold(text)):
        words = re.findall(r"[A-Za-z][\w+#.&'/-]*", sentence)
        for i, w in enumerate(words):
            w = re.sub(r"'s$", "", w.rstrip(".'/-"))
            inner_caps = bool(re.search(r"[a-z][A-Z]|[A-Z]{2}|\d", w))
            if w and w not in PLAIN_CAPS and (inner_caps or (i and w[0].isupper())):
                out.add(w)
    return out


class Checker:
    def __init__(self, facts, profile, job):
        self.facts = {f.id: f for f in facts if f.confirmed}
        parent = lambda f: f.parent.full_text() if f.parent else ""
        self.texts = {i: f"{f.full_text()} {parent(f)}" for i, f in self.facts.items()}
        self.all = fold("\n".join(self.texts.values()))
        self.known_words = {w.lower() for w in re.findall(r"[A-Za-z][\w+#.&'/-]*", self.all)}
        self.known_words |= {w.rstrip(".") for w in self.known_words}
        self.titles = fold(" | ".join(f.title for f in self.facts.values() if f.kind == "experience")).lower()
        self.about_user = fold(f"{profile.full_name} {profile.city}").lower()
        self.job = fold(f"{job.company} {job.title} {job.location}")
        self.job_title = fold(job.title).lower() or "\0"
        self.company = fold(job.company).lower() or "\0"
        self.jd = fold(job.description)
        self.jd_skills = [w.lower() for w in names(self.jd) if re.search(r"[a-z][A-Z]|[A-Z]{2,}|\d", w) and len(w) > 2]
        self.links = [x.lower() for x in (profile.linkedin, profile.website, profile.github, profile.email) if x]

    def line(self, where, text, fact_ids, *, letter=False, under=None):
        """Problems in one generated line. `under` = the job its bullet sits beneath."""
        out = []
        add = lambda why: out.append({"where": where, "line": text, "problem": why})
        if any(unicodedata.category(c) in ("Cf", "Co", "Cn") for c in text):
            add("Contains hidden characters")
        if re.search(r"\[[^\]]*\]|\{\{|\bTODO\b|\bTBD\b|\bXX+\b|lorem ipsum", text, re.I):
            add("Contains an unfilled placeholder")
        for link in re.findall(r"(?:https?://|www\.)\S+|\S+@\S+\.\w+", text):
            if not any(k in link.lower() or link.lower().rstrip(".,/") in k for k in self.links):
                add(f"Contains a link that is not yours: {link}")
        bad = [i for i in fact_ids if i not in self.facts]
        if bad:
            add("Cites a fact that does not exist or is not confirmed")
        cited = [self.facts[i] for i in fact_ids if i in self.facts]
        if not letter and not cited:
            add("Has no confirmed fact behind it")
        if under and any((f.parent_id or f.id) != under for f in cited):
            add("Uses a fact from a different job")
        # Numbers and claims must come from the facts the line cites. Skills and names in a
        # letter may come from any confirmed fact; on the resume they too must be cited.
        source = fold("\n".join(self.texts[f.id] for f in cited))
        self._claims(text, source, self.all if letter else source, letter, add)
        return out

    def _claims(self, text, source, wide, letter, add):
        text = fold(text)
        low, src = text.lower(), source.lower()
        # A letter may describe the employer, but anything that could be read as the user counts as a claim.
        mine = re.search(r"\b(?:I|I'm|I've|I'd|[Mm]y|me)\b", text)
        theirs = self.company in low or re.search(r"\b(?:you|your|the role|this role|the position|the team)\b", low)
        first_person = bool(mine or not theirs)
        known = numbers(source)
        title_numbers = numbers(self.job) if letter else {}
        for key, shown in numbers(text).items():
            if key not in known and key not in title_numbers:
                add(f"Number not in your facts: {shown}")
        for m in re.finditer(VAGUE_AMOUNT, low):
            if m[0] not in src:
                add(f"Amount not in your facts: {m[0]}")
        for m in re.finditer(r"\b([a-z]+|\d+)\+?[ -](?:years?|yrs?)\b", low):
            if (m[1].isdigit() or m[1] in NUMBER_WORDS) and not re.search(rf"\b{m[1]}\+?[ -](?:years?|yrs?)\b", src):
                add(f"Length of time not in your facts: {m[0]}")
        have = skills(wide, self.jd_skills)
        flagged = set()
        for s in sorted(skills(text, self.jd_skills)):
            if same_skill(s, have, wide.lower()) or (letter and re.search(rf"(?<!\w){re.escape(s.lower())}(?!\w)", self.job.lower())):
                continue
            # A letter may describe the employer's own work, but not claim it.
            if letter and not first_person and s.lower() in self.jd.lower():
                continue
            flagged.add(s.lower())
            add(f"Skill or term not in your facts: {s}")
        for w in sorted(names(text)):
            lw = w.lower()
            # In "Postgres-backed" only the capitalised part is a name.
            parts = [p.lower() for p in re.split(r"[/&-]", w) if p and not (p.islower() and "-" in w)] or [lw]
            if lw in flagged or lw in self.about_user or lw in self.known_words or all(
                    p in self.known_words or same_skill(p, set(), wide.lower()) for p in parts):
                continue
            if letter and (lw in self.job.lower() or (not first_person and lw in self.jd.lower())):
                continue
            add(f"Name or term not in your facts: {w}")
        subject = low
        if letter:  # the job's own title may contain "Senior" or "Lead"
            subject = subject.replace(self.job_title, " ")
        for claim, needs in CLAIMS.items():
            m = re.search(claim, subject)
            if m and not re.search(needs, src) and not (letter and not first_person):
                add(f"Claim not in your facts: {m[0]}")
        for rank in RANKS:
            if re.search(rf"\b{rank}\b(?!\s+(?:to|with|generation|time)\b)", subject) and rank in ("lead", "head"):
                hit = re.search(rf"\b{rank}\s+(?:\w+\s+)?(?:engineer|developer|designer|analyst|scientist|manager|of)\b", subject)
            else:
                hit = re.search(rf"\b{rank}\b", subject)
            if hit and rank not in self.titles and not (letter and not first_person) and not re.search(rf"\b{rank}\b", src):
                add(f"Job level not in your facts: {hit[0]}")


def check(resume, letter, answers, facts, profile, job):
    """Check all three documents. Returns {'ok': bool, 'problems': [...], 'checked': n}."""
    c = Checker(facts, profile, job)
    problems, n = [], 0
    s = resume.get("summary") or {}
    if s.get("text"):
        n += 1
        problems += c.line("Resume summary", s["text"], s["fact_ids"])
    for role in resume.get("roles", []):
        for b in role["bullets"]:
            n += 1
            f = c.facts.get(role["experience_id"])
            problems += c.line(f"Resume, {f.employer if f else 'unknown job'}", b["text"], b["fact_ids"], under=role["experience_id"])
    for p in resume.get("projects", []):
        n += 1
        problems += c.line("Resume projects", p["text"], p["fact_ids"])
    for i in resume.get("skill_ids", []):
        n += 1
        if i not in c.facts or c.facts[i].kind != "skill":
            problems.append({"where": "Resume skills", "line": str(i), "problem": "Skill is not in your facts"})
    prose = [("Cover letter", x) for x in letter]
    prose += [(f"Answer: {label[:80]}", x) for label, lines in answers.items() for x in lines]
    for where, line in prose:
        n += 1
        found = []
        for sentence in re.split(r"(?<=[.!?])\s+", line["text"]):
            found += c.line(where, sentence, line["fact_ids"], letter=True)
        problems += [{**p, "line": line["text"]} for p in found]
    return {"ok": not problems, "problems": problems, "checked": n}
