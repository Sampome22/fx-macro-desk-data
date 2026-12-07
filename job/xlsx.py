import zipfile, re, io, datetime
from xml.etree import ElementTree as ET
NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main", "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}
def _col(ref):
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group(0): n = n * 26 + ord(ch) - 64
    return n - 1
def read_sheet(data, name):
    """Minimal stdlib .xlsx reader: returns list of rows (lists) for the sheet named `name`."""
    z = zipfile.ZipFile(io.BytesIO(data) if isinstance(data, bytes) else data)
    wb = ET.fromstring(z.read("xl/workbook.xml"))
    rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
    rmap = {r.get("Id"): r.get("Target") for r in rels}
    target = None
    for s in wb.find("m:sheets", NS):
        if s.get("name") == name: target = rmap[s.get("{%s}id" % NS["r"])]
    if target is None: raise KeyError("sheet not found: " + name)
    target = target.lstrip("/"); target = target if target.startswith("xl/") else "xl/" + target
    ss = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", NS):
            ss.append("".join(t.text or "" for t in si.iter("{%s}t" % NS["m"])))
    rows = []
    for _, el in ET.iterparse(z.open(target)):
        if el.tag == "{%s}row" % NS["m"]:
            row = []
            for c in el.findall("m:c", NS):
                i = _col(c.get("r")); v = c.find("m:v", NS)
                val = None
                if v is not None and v.text is not None:
                    t = c.get("t")
                    if t == "s": val = ss[int(v.text)]
                    elif t in ("str", "inlineStr"): val = v.text
                    else:
                        try: val = float(v.text)
                        except ValueError: val = v.text
                while len(row) <= i: row.append(None)
                row[i] = val
            rows.append(row); el.clear()
    return rows
def xl_date(v):
    if isinstance(v, (int, float)): return (datetime.date(1899, 12, 30) + datetime.timedelta(days=int(v))).isoformat()
    return None
