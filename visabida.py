"""Public, hourly VisaBida calendar. No login or browser session."""
import datetime as dt
from html.parser import HTMLParser
import re
import urllib.request

URL = "https://visabida.com/slots"
BEIJING = dt.timezone(dt.timedelta(hours=8))


class Calendar(HTMLParser):
    def __init__(self):
        super().__init__()
        self.active = False
        self.cell = None
        self.rows = []

    def handle_starttag(self, tag, attrs):
        if tag == "section" and "slots-ssr-post" in dict(attrs).get("class", "").split():
            self.active = True
            self.city = ""
            self.row = []
        if not self.active:
            return
        if tag == "tr":
            self.row = []
        if tag in ("h3", "th", "td"):
            self.cell = ""

    def handle_data(self, text):
        if self.cell is not None:
            self.cell += text

    def handle_endtag(self, tag):
        if not self.active:
            return
        if tag == "section":
            self.active = False
        elif tag == "tr" and self.city and len(self.row) == 7:
            if self.row[1] == "普通面谈":
                self.rows.append((self.city, self.row))
        elif self.cell is not None and tag in ("h3", "th", "td"):
            if tag == "h3":
                match = re.match(r"(北京|上海|广州|武汉|沈阳)领馆", self.cell.strip())
                self.city = match[1] if match else ""
            else:
                self.row.append(self.cell.strip())
            self.cell = None


def parse(html):
    parser = Calendar()
    parser.feed(html)
    parser.close()
    rows = []
    for city, (visa, _, status, date, _, _, stamp) in parser.rows:
        if status not in ("观测到可约日期", "本次未观测到日期"):
            continue
        try:
            observed = dt.datetime.strptime(stamp, "%Y/%m/%d %H:%M").replace(tzinfo=BEIJING)
            day = (dt.datetime.strptime(date, "%Y年%m月%d日").date().isoformat()
                   if status == "观测到可约日期" else None)
        except ValueError:
            continue
        rows.append(dict(city=city, visa=visa, date=day, observed=observed.isoformat()))
    if not rows:
        raise ValueError("no recognized VisaBida interview rows")
    return rows


def fetch():
    request = urllib.request.Request(URL, headers={
        "User-Agent": "visaMonitor/1.0 (+https://github.com/null4536251/visamonitor)",
        "Accept": "text/html",
    })
    with urllib.request.urlopen(request, timeout=12) as response:
        return parse(response.read(2_000_000).decode("utf-8"))


def snapshot(cache, now):
    """Cache attempts too: a broken page must not cause burst-mode retries."""
    if not 0 <= now.timestamp() - cache.get("attempt", 0) < 3600:
        cache.clear()
        cache["attempt"] = now.timestamp()
        try:
            cache["rows"] = fetch()
        except Exception as exc:
            cache["error"] = str(exc) or type(exc).__name__
    if "error" in cache:
        raise ValueError(cache["error"])
    local = now.astimezone(BEIJING)
    records = []
    valid = 0
    for row in cache["rows"]:
        observed = dt.datetime.fromisoformat(row["observed"])
        if not dt.timedelta(0) <= local - observed < dt.timedelta(days=1):
            continue
        if row["date"] and row["date"] < local.date().isoformat():
            continue
        valid += 1
        if row["date"]:
            records.append(dict(row, source="VisaBida", age=observed.strftime("%m-%d %H:%M 北京时间")))
    if not valid:
        raise ValueError("no current VisaBida observations")
    return records
