from decimal import Decimal

from django.db import models
from django.db.models import Sum
from django.utils import timezone


class Singleton(models.Model):
    class Meta:
        abstract = True

    @classmethod
    def load(cls):
        return cls.objects.get_or_create(pk=1)[0]


class Config(Singleton):
    paused = models.BooleanField(default=True)
    live_mode = models.BooleanField(default=False, help_text="Off = dry run: forms are filled but never sent.")
    require_approval = models.BooleanField(default=True, help_text="You approve each application before it is sent.")
    daily_limit = models.PositiveIntegerField(default=10)
    cooldown_days = models.PositiveIntegerField(default=15)
    spend_limit = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal("25"))
    min_score = models.PositiveIntegerField(default=70)
    score_batch = models.PositiveIntegerField(default=40, help_text="Most jobs scored per search.")
    search_hours = models.PositiveIntegerField(default=6)
    target_titles = models.TextField(blank=True, default="")
    exclude_titles = models.TextField(blank=True, default="")
    locations = models.TextField(blank=True, default="")
    remote_ok = models.BooleanField(default=True)
    min_salary = models.PositiveIntegerField(null=True, blank=True)
    blocked_companies = models.TextField(blank=True, default="")
    boards = models.TextField(blank=True, default="")
    SPONSOR_FILTERS = [("history", "The post offers it, or the company has sponsored visas before"),
                       ("stated", "The post itself offers it"), ("any", "Show all jobs, even without sponsorship")]
    sponsor_filter = models.CharField(max_length=10, choices=SPONSOR_FILTERS, default="history")
    sponsor_companies = models.TextField(blank=True, default="", help_text="Companies you know sponsor visas.")
    all_companies = models.BooleanField(default=True, help_text="Search every company in boards.txt.")
    find_companies = models.BooleanField(default=True, help_text="Look for companies missing from boards.txt once a week.")
    companies_checked = models.DateTimeField(null=True, blank=True)
    related_titles = models.BooleanField(default=True, help_text="AI reads job titles that do not contain a target role.")
    titles_chosen = models.CharField(max_length=30, blank=True, default="", editable=False)  # what the best related titles were chosen from
    search_budget = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal("0.25"), help_text="AI spending on job search per day.")
    use_jobright = models.BooleanField(default=True)
    jobright_lists = models.TextField(blank=True, default="\n".join(
        f"2026-{x}-New-Grad" for x in ("Software-Engineer", "Data-Analysis", "Product-Management")))
    use_foorilla = models.BooleanField(default=True, help_text="Needs FOORILLA_API_KEY.")
    model_score = models.CharField(max_length=60, default="claude-sonnet-5-6")
    model_write = models.CharField(max_length=60, default="claude-opus-5-6")
    model_match = models.CharField(max_length=60, default="claude-opus-5-6")
    answers_rev = models.PositiveIntegerField(default=1, editable=False)
    last_search = models.DateTimeField(null=True, blank=True)
    heartbeat = models.DateTimeField(null=True, blank=True)
    notice = models.TextField(blank=True, default="")

    @staticmethod
    def lines(value):
        return [x.strip() for x in (value or "").splitlines() if x.strip()]


class Profile(Singleton):
    full_name = models.CharField(max_length=200, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=60, blank=True)
    city = models.CharField(max_length=200, blank=True)
    country = models.CharField(max_length=2, blank=True)
    linkedin = models.CharField(max_length=300, blank=True)
    website = models.CharField(max_length=300, blank=True)
    github = models.CharField(max_length=300, blank=True)
    resume_name = models.CharField(max_length=200, blank=True)
    resume_text = models.TextField(blank=True)

    @property
    def first_name(self):
        return self.full_name.split(" ", 1)[0]

    @property
    def last_name(self):
        return self.full_name.split(" ", 1)[1] if " " in self.full_name else ""


class Fact(models.Model):
    KINDS = [(k, k.title()) for k in
             ("summary", "experience", "bullet", "project", "skill", "education", "certification")]
    kind = models.CharField(max_length=20, choices=KINDS)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.CASCADE, related_name="bullets")
    text = models.TextField(blank=True)
    title = models.CharField(max_length=300, blank=True)       # job title or degree
    employer = models.CharField(max_length=300, blank=True)    # employer or school
    location = models.CharField(max_length=200, blank=True)
    start = models.CharField(max_length=40, blank=True)
    end = models.CharField(max_length=40, blank=True)
    confirmed = models.BooleanField(default=False)
    found_in_resume = models.BooleanField(default=True)
    order = models.PositiveIntegerField(default=0)
    source = models.CharField(max_length=10, default="resume",
                              choices=[("resume", "Resume"), ("linkedin", "LinkedIn"), ("github", "GitHub"), ("you", "You")])
    link = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["order", "id"]

    def full_text(self):
        return " ".join(x for x in (self.title, self.employer, self.location, self.start, self.end, self.text) if x)


class VisaAnswer(models.Model):
    country = models.CharField(max_length=2, unique=True)
    needs_now = models.BooleanField(null=True)                 # "Do you need visa sponsorship right now?"
    needs_future = models.BooleanField()                       # "...now or in the future?"
    authorized = models.BooleanField(null=True, blank=True)    # optional; blank goes to Needs you

    class Meta:
        ordering = ["country"]


class SavedAnswer(models.Model):
    """Fixed answers for sensitive or repeated questions. Never reworded by AI."""
    CATEGORIES = [
        ("salary", "Salary expectation"), ("start_date", "Start date or notice period"),
        ("relocation", "Willing to relocate"), ("onsite", "Willing to work on site"),
        ("previous", "Worked or interviewed here before"), ("source", "How did you hear about us"),
        ("ai_policy", "Agree to the employer's AI policy"), ("legal", "Legal terms and agreements"),
        ("demographic", "Demographic questions"), ("exact", "Exact question"),
    ]
    category = models.CharField(max_length=20, choices=CATEGORIES)
    question = models.TextField(blank=True, help_text="Only for the Exact question type.")
    answer = models.TextField()
    auto = models.BooleanField(default=True, help_text="Use without asking me.")

    class Meta:
        ordering = ["category", "id"]


class Job(models.Model):
    class Status(models.TextChoices):
        NEW = "new", "New"
        SKIPPED = "skipped", "Skipped"
        MATCHED = "matched", "Matched"
        CLOSED = "closed", "Closed"

    source = models.CharField(max_length=20)
    board = models.CharField(max_length=100)
    external_id = models.CharField(max_length=120)
    company = models.CharField(max_length=200)
    title = models.CharField(max_length=300)
    location = models.CharField(max_length=300, blank=True)
    country = models.CharField(max_length=2, blank=True)
    remote = models.BooleanField(default=False)
    salary = models.CharField(max_length=200, blank=True)
    salary_max = models.PositiveIntegerField(null=True, blank=True)
    description = models.TextField(blank=True)
    url = models.URLField(max_length=600)
    apply_url = models.URLField(max_length=600)
    posted_at = models.DateTimeField(null=True, blank=True)
    found_at = models.DateTimeField(default=timezone.now)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.NEW)
    skip_reason = models.CharField(max_length=300, blank=True)
    sponsorship = models.CharField(max_length=10, blank=True)  # yes, likely, no or blank for unknown
    sponsorship_note = models.CharField(max_length=300, blank=True)
    found_via = models.CharField(max_length=20, blank=True)    # Jobright or foorilla
    fit_score = models.PositiveIntegerField(null=True, blank=True)
    fit_reasons = models.JSONField(default=list, blank=True)
    fit_gaps = models.JSONField(default=list, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["source", "board", "external_id"], name="one_row_per_posting")]
        ordering = ["-fit_score", "-found_at"]


class Sponsor(models.Model):
    """A company seen sponsoring work visas in one country, and who says so."""
    key = models.CharField(max_length=200)
    country = models.CharField(max_length=2)
    note = models.CharField(max_length=200)
    seen_at = models.DateField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["key", "country"], name="one_row_per_sponsor")]


class CompanyBoard(models.Model):
    """Where a company found on a job site posts its own jobs. Blank source: not on a system the agent can use."""
    key = models.CharField(max_length=200, unique=True)
    source = models.CharField(max_length=20, blank=True)
    board = models.CharField(max_length=100, blank=True)
    checked_at = models.DateTimeField(default=timezone.now)


class Board(models.Model):
    """A company job board found after boards.txt was made. Dead ones are kept so they are not checked again."""
    line = models.CharField(max_length=120, unique=True)       # greenhouse:acme
    live = models.BooleanField(default=True)
    via = models.CharField(max_length=20, blank=True)
    found_at = models.DateTimeField(default=timezone.now)


class TitleMatch(models.Model):
    """What the AI said about one job title, for one set of target roles."""
    roles = models.CharField(max_length=12)
    title = models.CharField(max_length=210)
    verdict = models.CharField(max_length=5)                   # yes, maybe or no
    rank = models.PositiveSmallIntegerField(null=True)         # place among the related titles that fit the user best

    class Meta:
        constraints = [models.UniqueConstraint(fields=["roles", "title"], name="one_verdict_per_title")]


class Application(models.Model):
    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        WORKING = "working", "Working"
        READY = "ready", "Ready for review"
        APPROVED = "approved", "Approved"
        SUBMITTING = "submitting", "Submitting"
        CONFIRMED = "confirmed", "Confirmed"
        NEEDS_YOU = "needs_you", "Needs you"
        UNCONFIRMED = "unconfirmed", "Unconfirmed"
        FAILED = "failed", "Failed"
        DECLINED = "declined", "Declined"

    job = models.OneToOneField(Job, on_delete=models.PROTECT, related_name="application")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.QUEUED)
    step = models.CharField(max_length=30, blank=True)
    questions = models.JSONField(default=list, blank=True)
    answers = models.JSONField(default=dict, blank=True)
    answers_rev = models.PositiveIntegerField(default=0)     # settings version the answers came from
    user_answers = models.JSONField(default=dict, blank=True)
    pending = models.JSONField(default=list, blank=True)
    block_kind = models.CharField(max_length=20, blank=True)
    block_reason = models.TextField(blank=True)
    resume = models.JSONField(default=dict, blank=True)
    gaps = models.JSONField(default=list, blank=True)
    cover_letter = models.TextField(blank=True)
    fact_check = models.JSONField(default=dict, blank=True)
    resume_file = models.CharField(max_length=300, blank=True)
    letter_file = models.CharField(max_length=300, blank=True)
    screenshot = models.CharField(max_length=300, blank=True)
    confirmation = models.TextField(blank=True)
    sent_by_user = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)
    claimed_at = models.DateTimeField(null=True, blank=True)
    intent_at = models.DateTimeField(null=True, blank=True)     # saved BEFORE Submit is clicked
    submitted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-updated_at"]

    @property
    def cost(self):
        return self.ai_calls.aggregate(s=Sum("cost"))["s"] or Decimal(0)


class StepLog(models.Model):
    application = models.ForeignKey(Application, on_delete=models.CASCADE, related_name="steps")
    step = models.CharField(max_length=30)
    ok = models.BooleanField(default=True)
    detail = models.TextField(blank=True)
    seconds = models.FloatField(default=0)
    screenshot = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["id"]


class AICall(models.Model):
    application = models.ForeignKey(Application, null=True, blank=True, on_delete=models.SET_NULL, related_name="ai_calls")
    job = models.ForeignKey(Job, null=True, blank=True, on_delete=models.SET_NULL, related_name="ai_calls")
    step = models.CharField(max_length=30)
    model = models.CharField(max_length=60)
    tokens_in = models.PositiveIntegerField(default=0)
    tokens_cached = models.PositiveIntegerField(default=0)
    tokens_out = models.PositiveIntegerField(default=0)
    cost = models.DecimalField(max_digits=10, decimal_places=6, default=0)
    ok = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-id"]


class Activity(models.Model):
    """One line of the live log. AI lines also keep what was sent and what came back."""
    STATES = [("running", "Running"), ("done", "Done"), ("stopped", "Stopped"), ("failed", "Failed")]
    stage = models.CharField(max_length=30)
    state = models.CharField(max_length=10, choices=STATES, default="running")
    text = models.TextField(blank=True)
    job = models.ForeignKey(Job, null=True, blank=True, on_delete=models.SET_NULL, related_name="activity")
    application = models.ForeignKey(Application, null=True, blank=True, on_delete=models.SET_NULL, related_name="activity")
    call = models.ForeignKey(AICall, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    cost = models.DecimalField(max_digits=10, decimal_places=5, null=True)  # for lines made of many small calls
    sent = models.TextField(blank=True)
    got = models.TextField(blank=True)
    thinking = models.TextField(blank=True)
    seconds = models.FloatField(default=0)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    seen_at = models.DateTimeField(auto_now=True)  # last sign of life while running

    class Meta:
        ordering = ["-id"]

    @property
    def spent(self):
        return self.call.cost if self.call else self.cost
