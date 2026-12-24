"""Read-only tender documents. Credentials stay in the Railway volume."""
import csv
import hashlib
import io
import json
import os
import re
import secrets
import time
import urllib.parse
import urllib.error
import urllib.request
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

BASE="https://gentender.ru"
MAX_FILE=8*1024*1024
MAX_TEXT=100000
MAX_EXPANDED=32*1024*1024

def safe_url(url):
    if not isinstance(url,str) or not url.strip() or len(url)>2500 or any(ord(c)<32 for c in url):
        return None
    try:
        p=urllib.parse.urlsplit(urllib.parse.urljoin(BASE+"/",url))
        if p.scheme!="https" or p.netloc!="gentender.ru" or p.username or p.password or p.fragment:
            return None
        return p.geturl()
    except ValueError:
        return None

class SameHostRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        if not safe_url(newurl):
            raise ValueError("redirect host")
        return super().redirect_request(req,fp,code,msg,headers,newurl)

def request(url,token=None,body=None,limit=MAX_FILE):
    url=safe_url(url)
    if not url:
        raise ValueError("invalid URL")
    headers={"User-Agent":"SAK-STROY-tender-monitor/2.0"}
    if token:
        headers["Authorization"]="Bearer "+token
    data=None
    if body is not None:
        data=json.dumps(body,ensure_ascii=False).encode("utf-8")
        headers["Content-Type"]="application/json"
    req=urllib.request.Request(url,data=data,headers=headers)
    with urllib.request.build_opener(SameHostRedirect()).open(req,timeout=25) as response:
        raw=response.read(limit+1)
    if len(raw)>limit:
        raise ValueError("file too large")
    return raw

def api(path,token=None,body=None):
    return json.loads(request(BASE+path,token,body,2*1024*1024))

def get_docs(item,token=None):
    if item["law"]=="zmo":
        path="/api/tenders/"+urllib.parse.quote(item["id"],safe="")+"/files"
    else:
        if not token:
            raise PermissionError("connect first")
        if not re.fullmatch(r"\d{11,19}",item["id"]):
            raise ValueError("invalid registration number")
        path="/api/agent/documents?"+urllib.parse.urlencode({"regNumber":item["id"]})
    data=api(path,token if item["law"]!="zmo" else None)
    if not isinstance(data,dict):
        raise ValueError("unexpected document list")
    files=data.get("файлы",data.get("files"))
    if not isinstance(files,list):
        raise ValueError("unexpected document list")
    out=[]
    for f in files[:100]:
        if not isinstance(f,dict):
            continue
        name=str(f.get("имя") or f.get("name") or f.get("fileName") or f.get("file_name") or "").strip()[:250]
        url=safe_url(f.get("скачать") or f.get("url") or f.get("downloadUrl") or f.get("download_url"))
        revision=str(f.get("редакция") or f.get("revision") or "").strip().casefold()
        if not name or not url or (revision and revision not in {"действующая","current","active"}):
            continue
        if not any(d["url"]==url for d in out):
            out.append({"name":name,"url":url,"revision":revision})
    def rank(d):
        s=d["name"].casefold()
        return (0 if re.search(r"смет|лср|лсс|ведомост|ворм|вор\b|объем|объём",s) else 1 if re.search(r"техническ|тз\b|описание объекта",s) else 2,s)
    return sorted(out,key=rank)

class Credentials:
    def __init__(self,path):
        self.path=Path(path)
        self.pending=None
        self.last_check=0
        self.last_start=0
    def token(self):
        try:
            token=self.path.read_text(encoding="utf-8").strip()
            return token if re.fullmatch(r"gt_[A-Za-z0-9._~-]{8,500}",token) else None
        except OSError:
            return None
    def save(self,token):
        if not isinstance(token,str) or not re.fullmatch(r"gt_[A-Za-z0-9._~-]{8,500}",token):
            raise ValueError("unexpected token")
        tmp=self.path.with_name(self.path.name+"."+secrets.token_hex(8))
        try:
            fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(fd,"w",encoding="utf-8") as f:
                f.write(token)
            os.replace(tmp,self.path)
        finally:
            if tmp.exists():
                tmp.unlink()
    def start(self):
        now=time.monotonic()
        if self.pending and now<self.pending[1]:
            return self.pending[2]
        if self.last_start and now-self.last_start<60:
            raise RuntimeError("wait")
        self.last_start=now
        r=api("/api/agent/connect",body={"имя_агента":"SAK STROY — документы тендеров"})
        link=safe_url(r.get("ссылка_для_человека"))
        device=r.get("код_устройства")
        if not link or not isinstance(device,str) or not device or len(device)>2000:
            raise ValueError("unexpected connect response")
        self.pending=(device,now+600,link)
        return link
    def check(self):
        now=time.monotonic()
        if not self.pending or now>=self.pending[1]:
            self.pending=None
            return "expired"
        if self.last_check and now-self.last_check<5:
            return "wait"
        self.last_check=now
        try:
            r=api("/api/agent/connect/check",body={"код_устройства":self.pending[0]})
        except urllib.error.HTTPError as e:
            if e.code in (403,410):
                self.pending=None
                return "denied" if e.code==403 else "expired"
            raise
        token=r.get("токен")
        if not token:
            return "pending"
        self.save(token)
        self.pending=None
        return "ok"
    def unlink(self):
        self.pending=None
        self.path.unlink(missing_ok=True)

def item_key(item):
    return hashlib.sha256(item["id"].encode()).hexdigest()[:20]

def xml_text(raw):
    if re.search(br"<!\s*(?:DOCTYPE|ENTITY)",raw,re.I):
        raise ValueError("unsafe XML")
    return ET.fromstring(raw)

def text_lines(name,raw):
    ext=Path(name.lower()).suffix
    if ext==".pdf":
        from pypdf import PdfReader
        pdf=PdfReader(io.BytesIO(raw))
        if pdf.is_encrypted or len(pdf.pages)>80:
            raise ValueError("encrypted or large PDF")
        return [(f"стр. {i}",line[:400]) for i,p in enumerate(pdf.pages,1)
                for line in (p.extract_text() or "")[:MAX_TEXT].splitlines()][:1500]
    if ext==".csv":
        text=None
        for enc in ("utf-8-sig","cp1251"):
            try:
                text=raw.decode(enc)
                break
            except UnicodeError:
                pass
        if text is None:
            raise ValueError("encoding")
        return [(f"строка {i}",line[:400]) for i,line in enumerate(text[:MAX_TEXT].splitlines(),1)][:1500]
    if ext not in (".xlsx",".docx"):
        raise ValueError("unsupported format")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        if len(z.infolist())>1000 or sum(f.file_size for f in z.infolist())>MAX_EXPANDED:
            raise ValueError("expanded document too large")
        if ext==".docx":
            root=xml_text(z.read("word/document.xml"))
            ns={"w":"http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
            return [(f"абзац {i}"," ".join(t.text or "" for t in p.findall(".//w:t",ns))[:400])
                    for i,p in enumerate(root.findall(".//w:p",ns),1)][:1500]
        ns={"m":"http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        strings=[]
        if "xl/sharedStrings.xml" in z.namelist():
            root=xml_text(z.read("xl/sharedStrings.xml"))
            strings=["".join(t.text or "" for t in si.findall(".//m:t",ns)) for si in root.findall("m:si",ns)]
        result=[]
        for path in sorted(p for p in z.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml",p))[:15]:
            root=xml_text(z.read(path))
            for row in root.findall(".//m:row",ns):
                values=[]
                for cell in row.findall("m:c",ns)[:30]:
                    val=cell.findtext("m:v",default="",namespaces=ns)
                    if cell.get("t")=="s" and val.isdigit() and int(val)<len(strings):
                        val=strings[int(val)]
                    elif cell.get("t")=="inlineStr":
                        val="".join(t.text or "" for t in cell.findall(".//m:t",ns))
                    if val:
                        values.append(f"{cell.get('r','?')}={val}")
                if values:
                    result.append((path.rsplit("/",1)[-1]+": "+row.get("r","?")," | ".join(values)[:400]))
                if len(result)>=1500:
                    return result
        return result

MATERIAL=re.compile(r"асфальт|щеб[её]н|пес(?:ок|к[а-я])|дорожн\w+\s+покрыти|бордюр|бортов\w+\s+кам|мощени|плитк|срок\s+выполн|календарн\w+\s+дн|объ[её]м\s+работ",re.I)
def analyze_file(doc):
    raw=request(doc["url"])
    lines=text_lines(doc["name"],raw)
    hits=[(loc,line) for loc,line in lines if MATERIAL.search(line)][:12]
    return hits,len(lines)
