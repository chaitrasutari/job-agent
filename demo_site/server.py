"""Practice employers on this computer. Pages copy the structure of the three real systems; nothing leaves the machine.

python demo_site/server.py [port]
"""
import json
import sys
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

RECEIVED = []
CSS = """body{font:15px system-ui;max-width:640px;margin:2rem auto;padding:0 1rem;color:#222}label,legend,.application-label{display:block;margin:1rem 0 .3rem;font-weight:600}
input:not([type=radio]):not([type=checkbox]),textarea,select{width:100%;padding:.5rem;box-sizing:border-box}fieldset{border:0;padding:0;margin:0}
.opts label{display:inline;font-weight:400;margin-right:1rem}button{margin-top:.4rem;padding:.6rem 1rem}.menu{border:1px solid #999}.menu div{padding:.4rem;cursor:pointer}
.on{background:#111;color:#fff}.trap{position:absolute;left:-9999px}.demo{background:#ffe9a8;padding:.4rem .7rem;font-size:13px}"""


def field(label, name, kind="text", req=True, extra=""):
    star = " *" if req else ""
    r = "required" if req else ""
    if kind == "textarea":
        return f'<div class="field-wrapper"><label for="{name}">{label}{star}</label><textarea id="{name}" name="{name}" {r}></textarea></div>'
    return f'<div class="field-wrapper"><label for="{name}">{label}{star}</label><input id="{name}" name="{name}" type="{kind}" {r} {extra}></div>'


def combo(label, name, options, req=True):
    """Behaves like the react-select boxes on Greenhouse: a text input whose choices appear when opened."""
    items = json.dumps(options).replace('"', "&quot;")
    return f"""<div class="field-wrapper"><label id="{name}-l" for="{name}">{label}{' *' if req else ''}</label>
<div class="combo" data-options="{items}"><span class="chosen"></span><input id="{name}" role="combobox" aria-labelledby="{name}-l" autocomplete="off" {'aria-required="true"' if req else ''}>
<input type="hidden" name="{name}"><input required tabindex="-1" aria-hidden="true" style="opacity:0;height:2px"><div class="menu" hidden></div></div></div>"""


JS = """document.querySelectorAll('.combo').forEach(c=>{const i=c.querySelector('[role=combobox]'),m=c.querySelector('.menu'),all=JSON.parse(c.dataset.options);
const show=()=>{m.innerHTML='';all.filter(o=>o.toLowerCase().includes(i.value.toLowerCase())).forEach(o=>{const d=document.createElement('div');d.setAttribute('role','option');d.textContent=o;
d.onmousedown=e=>{e.preventDefault()};d.onclick=()=>{c.querySelector('.chosen').textContent=o;c.querySelector('[type=hidden]').value=o;i.value='';m.hidden=true};m.append(d)});m.hidden=false};
i.onfocus=show;i.onclick=show;i.oninput=show;i.onblur=()=>m.hidden=true;i.onkeydown=e=>{if(e.key==='Escape')m.hidden=true}});
document.querySelectorAll('.yn').forEach(y=>y.querySelectorAll('button').forEach(b=>b.onclick=()=>{y.querySelectorAll('button').forEach(x=>x.className='');b.className='on';y.querySelector('input').value=b.textContent}));
document.querySelector('form')?.addEventListener('submit',e=>{const bad=[...document.querySelectorAll('.combo')].filter(c=>c.querySelector('[aria-required]')&&!c.querySelector('[type=hidden]').value)
.concat([...document.querySelectorAll('.yn')].filter(y=>!y.querySelector('input').value));if(bad.length){e.preventDefault();document.getElementById('err').textContent='This field is required'}});"""

US = "Are you legally authorized to work in the United States?"
VISA = "Will you now or in the future require sponsorship for employment visa status?"


def yn(label, name):
    return (f'<div class="ashby-application-form-field-entry"><label class="ashby-application-form-question-title">{label} *</label>'
            f'<div class="yn"><button type="button">Yes</button> <button type="button">No</button><input type="hidden" name="{name}"></div></div>')


def lever_choice(label, name):
    return (f'<div class="application-question"><div class="application-label">{label}<span class="required">✱</span></div><div class="opts">'
            + "".join(f'<label><input type="radio" name="{name}" value="{o}" required> {o}</label>' for o in ("Yes", "No")) + "</div></div>")


GH = (field("First Name", "first_name") + field("Last Name", "last_name") + field("Email", "email", "email") + field("Phone", "phone", "tel")
      + '<div class="field-wrapper"><label for="resume">Resume/CV *</label><input id="resume" name="resume" type="file" accept=".pdf"></div>'
      + '<div class="field-wrapper"><label for="cover_letter">Cover Letter</label><input id="cover_letter" name="cover_letter" type="file"></div>'
      + field("LinkedIn Profile", "linkedin", req=False) + '<input class="trap" name="website_url" tabindex="-1">')
LV = ('<div class="application-question"><div class="application-label">Resume/CV <span class="required">✱</span></div><input type="file" name="resume" required></div>'
      + field("Full name", "name") + field("Email", "email", "email") + field("Phone", "phone", "tel") + field("Current company", "org", req=False))
AS = (field("Name", "name") + field("Email", "email", "email") + field("Phone", "phone", "tel")
      + '<div class="ashby-application-form-field-entry"><label class="ashby-application-form-question-title">Resume *</label><input type="file" name="resume" style="display:none"><button type="button">Upload File</button></div>')

CONSENT = '<label><input type="checkbox" name="marketing" value="yes"> Tailspin has my consent to contact me about future jobs.</label>'

JD = {"py": "We build tools for small businesses.\n\nWhat you need\n- Python and Django in production\n- PostgreSQL\n- Redis or similar caching\n- Docker\n- Kubernetes\n\nWhat you will do\n- Design and run backend services\n\nWe sponsor work visas for this role.",
      "data": "We move data for hospitals.\n\nWhat you need\n- Python\n- Airflow\n- PostgreSQL\n- AWS\n- Snowflake\n\nWhat you will do\n- Own nightly pipelines\n\nVisa sponsorship is available.",
      "ml": "We train models.\n\nWhat you need\n- PyTorch\n- CUDA\n- Published research\n\nWe sponsor work visas for this role.",
      "nosponsor": "We run shops.\n\nWhat you need\n- Python and Django\n- PostgreSQL\n\nWe are unable to sponsor visas for this role."}
JOBS = {
    "greenhouse": ("Fabrikam", "Senior Backend Engineer", "San Francisco, CA", "py", GH + combo(US, "auth", ["Yes", "No"]) + combo(VISA, "visa", ["Yes", "No"]) + field("Why do you want to work here?", "why", "textarea")),
    "lever": ("Tailspin", "Software Engineer, Platform", "Remote, United States", "py", LV + CONSENT + lever_choice(US, "auth") + lever_choice(VISA, "visa") + field("Add a cover letter or anything else you want to share", "comments", "textarea", False)),
    "ashby": ("Proseware", "Data Engineer", "New York, NY", "data", AS + yn(US, "auth") + yn(VISA, "visa") + field("Tell us about a system you are proud of", "proud", "textarea")),
    "legal": ("Litware", "Backend Engineer", "Austin, TX", "py", GH + combo("Agreement to Arbitrate", "arb", ["I agree", "I do not agree"]) + combo("AI Policy for Application", "ai", ["Yes", "No"])),
    "captcha": ("Wingtip", "Python Engineer", "Seattle, WA", "py", GH + '<div data-captcha="recaptcha" style="width:300px;height:76px;border:1px solid #999">CAPTCHA (practice)</div>'),
    "unclear": ("Adatum", "Backend Engineer, Billing", "Boston, MA", "py", GH),
    "germany": ("Lucerne", "Backend Engineer", "Berlin, Germany", "py", GH + combo("Are you authorized to work in the country where this job is based?", "auth", ["Yes", "No"])),
    "login": ("Woodgrove", "Software Engineer", "Chicago, IL", "py", ""),
    "closed": ("Coho", "Software Engineer, Data", "Denver, CO", "data", None),
    "ml": ("Trey", "Machine Learning Engineer", "San Francisco, CA", "ml", GH),
    "nosponsor": ("Contoso", "Backend Engineer, Stores", "Portland, OR", "nosponsor", GH),
    "sales": ("Margie", "Sales Manager", "San Francisco, CA", "ml", GH),
}


def page(body, title="Practice employer"):
    return f"<!doctype html><meta charset=utf-8><title>{title}</title><style>{CSS}</style><p class=demo>Practice page. Nothing here reaches a real employer.</p>{body}<script>{JS}</script>"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, body, status=200, kind="text/html; charset=utf-8"):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/jobs.json":
            return self.send(json.dumps([dict(external_id=k, company=v[0], title=v[1], location=v[2], description=JD[v[3]], path=f"/{k}")
                                         for k, v in JOBS.items()]), kind="application/json")
        if self.path == "/received.json":
            return self.send(json.dumps(RECEIVED), kind="application/json")
        key = self.path.strip("/")
        if key not in JOBS:
            return self.send(page("<h1>Not found</h1>"), 404)
        company, title, loc, _, form = JOBS[key]
        if form is None:
            return self.send(page("<h1>Sorry</h1><p>This job is no longer accepting applications.</p>"))
        if key == "login":
            return self.send(page("<h1>Sign in to apply</h1><form><label>Email<input type=email></label><label>Password<input type=password></label></form>"))
        self.send(page(f'<h1>{title}</h1><p>{company}, {loc}</p><form method="post" enctype="multipart/form-data" novalidate>{form}<p id="err"></p><button type="submit">Submit application</button></form>', title))

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        msg = BytesParser().parsebytes(b"Content-Type: " + self.headers["Content-Type"].encode() + b"\r\n\r\n" + raw)
        got = {}
        for part in msg.get_payload():
            name = part.get_param("name", header="content-disposition")
            data = part.get_payload(decode=True) or b""
            got[name] = {"file": part.get_filename(), "bytes": len(data), "pdf": data[:4] == b"%PDF"} if part.get_filename() else data.decode()
        key = self.path.strip("/")
        RECEIVED.append({"job": key, "form": got})
        if key == "unclear":
            return self.send(page("<h1>Our jobs</h1><p>See what else we do.</p>"))
        self.send(page("<h1>Thank you for applying</h1><p>We have received your application.</p>"))


def serve(port=8099):
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8099
    print(f"Practice site on http://127.0.0.1:{port}/greenhouse")
    serve(port).serve_forever()
