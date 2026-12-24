#!/usr/bin/env python3
"""Local Magento knowledge experiment. Only stdlib, Hermes CLI and loopback Ollama."""
import argparse
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TASK = r"""Magento Open Source 2.4.8 and Hyva. Work from this request only. Do not use tools.
You have a product badge view model fetched through the Hyva ViewModelRegistry.
It needs to be a valid Magento view model and supply cache tags from an injected
product that already provides its own cache identities. Choose the two distinct
PHP interface imports in full namespace form (no leading slash, alias or use).
Give the name of the method returning tags and a PHP return statement delegating
directly to $this->product. Give the layout XML argument name for Magento's
ordinary block getViewModel() conventional data key.
A different symptom: the badge's Tailwind utility is absent after a template edit.
This fictional theme ships package-lock.json in web/tailwind with these scripts:
{"scripts":{"prepare-assets":"node prepare-demo-inputs.mjs",
"prebuild":"npm run prepare-assets","watch":"npm run build -- --watch",
"build":"tailwindcss --minify --input ./demo.css -o ../css/styles.css"}}
From that directory, give the exact reproducible npm clean install command, then
the single npm script invocation for a release build with generated inputs,
the automatic lifecycle hook, and the output path relative to this directory.
Use exactly these nine string keys in one valid JSON object. Escape PHP namespace
separators as double backslashes in JSON. No markdown, commentary or tools.
vm_interface, tag_interface, tag_method, php_return, layout_key, install, build, hook, css
"""
# Deliberately short reference excerpts written for the aided round.
NOTES = r"""
Reference notes for a related example:
A category label used through the Hyva registry implements
Magento\Framework\View\Element\Block\ArgumentInterface. If it contributes cache
tags, it also implements Magento\Framework\DataObject\IdentityInterface.
Its public getIdentities() returns $this->category->getIdentities().
A conventional layout entry uses <argument name="view_model" xsi:type="object">.
For a locked npm project use npm ci. Running npm run NAME automatically invokes
preNAME when present with default lifecycle settings. Read the current package
scripts and the -o option rather than assuming legacy command names.
"""
OLLAMA_PORT = 11434

def local_get(path):
    conn = http.client.HTTPConnection('127.0.0.1', OLLAMA_PORT, timeout=6)
    try:
        conn.request("GET",path)
        res=conn.getresponse()
        if res.status != 200:
            raise RuntimeError("Ollama did not return HTTP 200 for "+path)
        return json.load(res)
    finally:
        conn.close()

def handler_for(tag, token, marker, seen):
    # Accept only a tagged task for the chosen model. Do not expose tools.
    class Relay(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass

        def do_GET(self):
            if self.path!="/v1/models":
                return self.send_error(404)
            self.send_response(200)
            self.send_header("Content-Type","application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"object":"list","data":[{"id":tag,"object":"model","owned_by":"local"}]}).encode())

        def do_POST(self):
            if self.path!="/v1/chat/completions" or self.headers.get("Authorization")!="Bearer "+token:
                return self.send_error(403)
            size=int(self.headers.get("Content-Length","0"))
            if not 0<size<=2000000:
                return self.send_error(400)
            body=json.loads(self.rfile.read(size))
            messages=body.get("messages",[])
            if body.get("model")!=tag or not any(m.get("role")=="user" and marker in str(m.get("content")) for m in messages):
                return self.send_error(400)
            # Pass only messages and fixed generation settings. Never forward tool definitions.
            request={"model":tag,"messages":messages,"temperature":0,"stream":bool(body.get("stream"))}
            conn=http.client.HTTPConnection("127.0.0.1", OLLAMA_PORT,timeout=540)
            try:
                conn.request("POST","/v1/chat/completions",json.dumps(request),{"Content-Type":"application/json"})
                res=conn.getresponse()
                self.send_response(res.status)
                self.send_header("Content-Type",res.getheader("Content-Type","application/json"))
                self.end_headers()
                while True:
                    data=res.read1(16384)
                    if not data: break
                    self.wfile.write(data)
                seen.append(res.status)
            finally:
                conn.close()
    return Relay

REQUIRED = ("--safe-mode", "--quiet", "--max-turns", "--base-url",
            "--provider", "--api-key", "--model", "--query")
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def isolated_env(tmp):
    profile = Path(tmp) / "hermes"
    profile.mkdir(mode=0o700, exist_ok=True)
    env = {"PATH": os.environ["PATH"], "HOME": tmp, "HERMES_HOME": str(profile),
           "NO_PROXY": "localhost,127.0.0.1", "LANG": "C.UTF-8", "NO_COLOR": "1",
           "COLUMNS": "200", "TERM": "dumb"}
    for key in ("USER", "LOGNAME", "HERMES_RUNTIME_DIR"):
        if os.environ.get(key):
            env[key] = os.environ[key]
    return env


def hermes_candidates(override):
    # Resolve paths before changing HOME. A shell launcher may look for its
    # installation relative to HOME or HERMES_HOME and fail in a fresh profile.
    if override:
        paths = [Path(override).expanduser()]
    else:
        home = Path.home()
        found = shutil.which("hermes")
        paths = [Path(found)] if found else []
        paths.append(home / ".local/bin/hermes")
        roots = [home / ".hermes"]
        if os.environ.get("HERMES_HOME"):
            roots.insert(0, Path(os.environ["HERMES_HOME"]).expanduser())
        for root in roots:
            for venv in (".hermes", "venv", ".venv"):
                paths.append(root / "hermes-agent" / venv / "bin/hermes")
    seen = set()
    for path in paths:
        if path.is_file() and os.access(path, os.X_OK) and path.resolve() not in seen:
            seen.add(path.resolve())
            yield str(path.absolute())


def failure_hint(output):
    # Never echo arbitrary subprocess output, which may contain credentials.
    error = re.search(r"(?:ModuleNotFoundError|ImportError): No module named ['\"]([\w.]+)", output)
    if error:
        return "missing Python module " + error.group(1)
    for fragment, hint in (
        ("permission denied", "permission denied"),
        ("no such file", "file or interpreter missing"),
        ("not found", "command or file missing"),
        ("unrecognized arguments", "arguments rejected"),
        ("invalid choice", "command rejected"),
        ("traceback (most recent call last)", "Python startup error"),
    ):
        if fragment in output.lower():
            return hint
    return "no diagnostic output" if not output.strip() else "unexpected CLI output"


def find_hermes(override=None):
    failures = []
    for cli in hermes_candidates(override):
        with tempfile.TemporaryDirectory(prefix="magento-check-") as tmp:
            try:
                result = subprocess.run([cli, "chat", "--help"], cwd=tmp, env=isolated_env(tmp),
                                        stdin=subprocess.DEVNULL, text=True, errors="replace",
                                        capture_output=True, timeout=60)
            except subprocess.TimeoutExpired:
                failures.append(f"{cli} timed out after 60s")
                continue
            except OSError as exc:
                failures.append(f"{cli} could not start ({exc.strerror})")
                continue
        output = ANSI.sub("", result.stdout + "\n" + result.stderr)
        flags = set(re.findall(r"(?<![\w-])--[\w-]+", output))
        if result.returncode or not flags.intersection(REQUIRED):
            failures.append(f"{cli} exit {result.returncode}, no usable help ({failure_hint(output)})")
            continue
        missing = [flag for flag in REQUIRED if flag not in flags]
        if missing:
            raise RuntimeError(f"{cli} chat --help does not list {', '.join(missing)}. "
                               "Check hermes --version or select a compatible CLI with --hermes PATH.")
        return cli
    if not failures:
        raise RuntimeError("No executable Hermes CLI found. Specify --hermes /absolute/path/to/hermes.")
    raise RuntimeError("Hermes chat --help failed in isolation. " + " | ".join(failures) +
                       ". Check type -a hermes and hermes chat --help in your shell.")


def trial(cli,tag,mode):
    token=secrets.token_hex(24)
    marker="Magento practice task v1"
    prompt=marker+"\n"+TASK+(NOTES if mode=="assisted" else "")
    seen=[]
    with tempfile.TemporaryDirectory(prefix="magento-quiz-") as tmp:
        env=isolated_env(tmp)
        server=ThreadingHTTPServer(("127.0.0.1",0),handler_for(tag,token,marker,seen))
        threading.Thread(target=server.serve_forever,daemon=True).start()
        cmd=[cli,"chat","--safe-mode","--quiet","--max-turns","1","--provider","custom",
             "--base-url",f"http://127.0.0.1:{server.server_port}/v1","--api-key",token,
             "--model",tag,"--query",prompt]
        start=time.monotonic()
        try:
            proc=subprocess.run(cmd,env=env,cwd=tmp,stdin=subprocess.DEVNULL,
                                capture_output=True,text=True,timeout=600)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"{mode} timed out after 600s. No fallback used.") from None
        finally:
            server.shutdown()
            server.server_close()
        if proc.returncode or seen!=[200] or not proc.stdout.strip():
            raise RuntimeError(f"{mode} incomplete (Hermes exit {proc.returncode}, local HTTP {seen}). "
                               "Check hermes chat --help, model tag and local Ollama. No fallback used.")
        return {"seconds":round(time.monotonic()-start,2),"http":seen,"answer":proc.stdout.strip().replace(token,"[removed]")}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model",default="qwen4:35b-a3b",help="An installed local Ollama tag")
    parser.add_argument("--check",action="store_true",help="Check prerequisites without generating answers")
    parser.add_argument("--hermes",metavar="PATH",help="Use this Hermes executable only")
    args=parser.parse_args()
    cli=find_hermes(args.hermes)
    print("Hermes CLI:",cli,flush=True)
    tag=args.model
    tags={m["name"]:m for m in local_get("/api/tags")["models"]}
    if tag not in tags or "cloud" in tag.lower() or tags[tag].get("remote_host") or tags[tag].get("remote_model"):
        raise RuntimeError("Select an installed, local-only model using --model and the exact name from ollama list.")
    print("Hermes and local Ollama tag present:",tag,flush=True)
    if args.check: return
    out=Path.home()/".local"/"state"/"magnesium-quiz"
    out.mkdir(parents=True,exist_ok=True,mode=0o700)
    report=out/("run-"+secrets.token_hex(5)+".json")
    data={"experiment":"magento-quiz-v1","tag":tag,"digest":tags[tag].get("digest"),"trials":{}}
    for mode in ("baseline","assisted"):
        print("Starting",mode,flush=True)
        data["trials"][mode]=trial(cli,tag,mode)
        pending=report.with_suffix(".tmp")
        pending.write_text(json.dumps(data,indent=2)+"\n")
        pending.replace(report)
        print("Saved",mode,"to",report,flush=True)
    print("Both responses captured. Review locally before sharing. No code was executed from the answers.")

if __name__=="__main__":
    os.umask(0o077)
    try:
        main()
    except (RuntimeError,OSError,ValueError,KeyError,subprocess.SubprocessError,http.client.HTTPException) as e:
        sys.exit("STOP: "+str(e))
