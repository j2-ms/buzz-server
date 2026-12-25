"""Private Pi connection check, run by the bound UID in an isolated interpreter.

No Pi extension, user profile, shell command or target-owned Python runs here.
Only a fixed result and a file change detector go back to the operator.
"""
from contextlib import closing
import ctypes
import fcntl
import hashlib
import http.client
import ipaddress
import os
import re
import secrets
import signal
import ssl
import sys
from urllib.parse import urlsplit

from .recovery_target import DIRECTORY, Rejected, check_account, encode, folder, parse, public, read, require


PROVIDER = "buzz-server"
MAX_JSON = 65536
TEST_MESSAGE = "Reply with OK."


def base_url(value):
    """Use the same authority and literal path in Python and Pi's URL parser."""
    if not isinstance(value, str) or not re.fullmatch(r"https?://[A-Za-z0-9._~:/\[\]+-]{1,2048}", value):
        return None
    try:
        url = urlsplit(value)
        host = url.hostname or ""
        port = url.port
        if not host or port == 0:
            return None
        try:
            address = ipaddress.ip_address(host)
            if url.scheme == "http" and not address.is_loopback:
                return None
            host = f"[{host}]" if address.version == 6 else host
        except ValueError:
            # Reject shortened, octal and hexadecimal IPv4 forms as well.
            if (url.scheme != "https" or len(host) > 253
                    or re.fullmatch(r"(?:[0-9]+|0x[0-9a-f]*)", host.split(".")[-1])
                    or not all(re.fullmatch("[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                               for label in host.split("."))):
                return None
        authority = host if port is None else f"{host}:{port}"
        if (url.netloc.lower() != authority or not re.fullmatch(r"(?:/[A-Za-z0-9._~:+-]+)*/?", url.path)
                or any(part in {".", ".."} for part in url.path.split("/"))):
            return None
        path = url.path.removesuffix("/").removesuffix("/chat/completions")
        return f"{url.scheme}://{authority}{path}"
    except ValueError:
        return None


def valid_model(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[@a-zA-Z0-9][@a-zA-Z0-9_./:+-]{0,254}", value))


def valid_key(value):
    # Pi resolves !command and $NAME in apiKey. Accept only literal bearer
    # tokens and catch an accidental Buzz identity paste before any request.
    return (isinstance(value, str) and len(value) <= 2048
            and not value.lower().startswith(("nsec1", "npub1"))
            and bool(re.fullmatch(r"[a-zA-Z0-9._~+/-]+=*", value)))


def provider(url, model, key):
    require(base_url(url) == url and url is not None and valid_model(model) and valid_key(key), "custom")
    return {"baseUrl": url, "api": "openai-completions", "apiKey": key, "models": [{"id": model}]}


def complete_body(response):
    """Reject a valid JSON prefix of an incomplete or ambiguous HTTP message."""
    headers = response.headers
    lengths = headers.get_all("Content-Length", [])
    transfers = headers.get_all("Transfer-Encoding", [])
    if headers.defects or "Content-Range" in headers:
        raise ValueError()
    if transfers:
        if lengths or len(transfers) != 1 or transfers[0].lower() != "chunked" or not response.chunked:
            raise ValueError()
        # Use a fixed buffer even for a very large declared chunk. A complete
        # response must terminate in a zero chunk before this buffer fills.
        data = bytearray(MAX_JSON + 1)
        size = response.readinto(data)
        if size > MAX_JSON or not response.isclosed():
            raise ValueError()
        return data[:size]
    if len(lengths) != 1 or not re.fullmatch("[0-9]+", lengths[0]):
        raise ValueError()
    size = int(lengths[0])
    if size > MAX_JSON or response.length != size:
        raise ValueError()
    data = response.read(size)
    if len(data) != size:
        raise ValueError()
    return data


def answer(response, model):
    if response.status in (401, 403):
        return "access"
    if response.status in (400, 404, 422):
        return "model"
    if response.status == 429:
        return "limit"
    if 300 <= response.status < 400:
        return "redirect"
    if response.status != 200:
        return "unavailable"
    try:
        data = parse(complete_body(response))
        if not isinstance(data["choices"], list) or not isinstance(data["model"], str):
            return "invalid"
        choice, = data["choices"]
        message = choice["message"]
        if ("error" in data or choice.get("finish_reason", "stop") != "stop"
                or message["role"] != "assistant" or message.get("tool_calls")
                or message.get("function_call") or message.get("refusal")
                or not isinstance(message["content"], str) or not message["content"].strip()):
            return "invalid"
        return "answered" if data["model"] == model else "other_model"
    except (LookupError, TypeError, ValueError, RecursionError, Rejected, http.client.HTTPException):
        return "invalid"


def probe(url, model, key):
    """One small direct request, with no redirects, ambient proxy, tools or retries."""
    endpoint = urlsplit(url)
    connection = http.client.HTTPSConnection if endpoint.scheme == "https" else http.client.HTTPConnection
    # Without a port http.client may parse the final IPv6 component as one.
    port = endpoint.port if endpoint.port is not None else (443 if endpoint.scheme == "https" else 80)
    payload = {"model": model, "messages": [{"role": "user", "content": TEST_MESSAGE}],
               "max_tokens": 16, "stream": False}

    def expired(*_):
        raise TimeoutError

    previous = signal.signal(signal.SIGALRM, expired)
    try:
        signal.alarm(20)  # bound DNS, TLS, headers and slow bodies together
        with closing(connection(endpoint.hostname, port, timeout=12)) as client:
            client.request("POST", endpoint.path + "/chat/completions", encode(payload), headers={
                "Content-Type": "application/json", "Accept": "application/json", "Connection": "close",
                "Authorization": "Bearer " + key,
            })
            with client.getresponse() as response:
                return answer(response, model)
    except ssl.SSLCertVerificationError:
        return "certificate"
    except TimeoutError:
        return "timeout"
    except (OSError, http.client.HTTPException, ValueError):
        return "unavailable"
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def check_extensions(directory):
    # Auto-discovered Pi extensions can register their own providers without
    # appearing in settings.json. Loading them is outside this guide's remit.
    with folder(directory, "extensions", optional=True) as extensions:
        if extensions is not None:
            with os.scandir(extensions) as entries:
                require(next(entries, None) is None, "custom")


def snapshot(directory):
    """Refuse competing credentials and routing rules. Preserve unrelated settings."""
    check_extensions(directory)
    stamps, files = [], {}
    for name in ("auth.json", "models.json", "settings.json"):
        try:
            info = os.stat(name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            stamps.append(None)
            files[name] = {}
            continue
        value = parse(read(directory, name, MAX_JSON)[1])
        require(isinstance(value, dict), "custom")
        after = os.stat(name, dir_fd=directory, follow_symlinks=False)
        require(os.path.samestat(info, after) and info.st_ctime_ns == after.st_ctime_ns, "changed")
        files[name] = value
        # Bind consent to the inspected files without exporting a credential hash.
        stamps.append((info.st_dev, info.st_ino, info.st_ctime_ns))
    token = hashlib.sha256(encode(stamps)).hexdigest()
    models, settings = files["models.json"], files["settings.json"]
    require(not files["auth.json"] and not any(settings.get(field) for field in
            ("enabledModels", "packages", "extensions")), "custom")
    if not models:
        require(not {"defaultProvider", "defaultModel"}.intersection(settings), "custom")
        return token, "empty", PROVIDER, None, settings
    require(set(models) == {"providers"} and isinstance(models["providers"], dict)
            and len(models["providers"]) == 1, "custom")
    name, existing = next(iter(models["providers"].items()))
    require(re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", name) and isinstance(existing, dict), "custom")
    try:
        model = existing["models"][0]["id"]
        saved = [existing["baseUrl"], model, existing["apiKey"]]
        require(provider(*saved) == existing, "custom")
    except (LookupError, TypeError):
        raise Rejected("custom") from None
    state = "saved"
    if settings.get("defaultProvider") != name or settings.get("defaultModel") != model:
        # A disconnect between file publications leaves the entire tested
        # connection in models.json. Re-test it before completing selection.
        require(settings.get("defaultProvider") == name or
                name == PROVIDER and not {"defaultProvider", "defaultModel"}.intersection(settings), "custom")
        state = "unfinished"
    return token, state, name, saved, settings


def publish(directory, name, value, previous):
    raw = encode(value)
    require(len(raw) <= MAX_JSON)
    temp = ".connection-" + secrets.token_hex(16)
    fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            prior = read(directory, name, MAX_JSON)[1]
        except FileNotFoundError:
            require(not previous, "changed")
            require(ctypes.CDLL(None).renameat2(directory, os.fsencode(temp), directory, os.fsencode(name), 1) == 0)
        else:
            # An unrelated edit may have landed during the file flush.
            require(parse(prior) == previous, "changed")
            os.replace(temp, name, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        try:
            os.unlink(temp, dir_fd=directory)
        except FileNotFoundError:
            pass


def check_agent(agent, ident, request):
    doc = parse(read(agent, "definition.json", 131072)[1])
    require(set(doc) - {"owner_auth"} == {"version", "id", "desired", "identity", "revision", "config"}
            and doc["id"] == ident and type(doc["version"]) is int and doc["version"] == 1
            and doc["desired"] == "stopped"
            and doc["identity"] == request["identity"] and doc["revision"] == request["revision"]
            and type(doc["revision"]) is int and doc["config"]["provider"] == {"kind": "pi-managed"}
            and doc["config"]["harness"] == {"kind": "pi", "command": "/usr/local/bin/pi-acp"}
            and public(read(agent, "identity.key", 64)[1].decode("ascii")) == doc["identity"], "changed")
    # Project settings can take precedence over the defaults we select.
    with folder(agent, "work/.pi", optional=True) as project:
        if project is not None:
            check_extensions(project)
            try:
                os.stat("settings.json", dir_fd=project, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise Rejected("custom")


def connect_agent(agent, ident, directory, request):
    fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
    check_agent(agent, ident, request)
    token, state, name, saved, settings = snapshot(directory)
    if request["operation"] == "inspect":
        return f"{state} {token}"
    require(request["operation"] == "test" and request["token"] == token, "changed")
    selected = saved if request["connection"] is None else request["connection"]
    require(isinstance(selected, list) and len(selected) == 3)
    candidate = provider(*selected)
    chosen = {**settings, "defaultProvider": name, "defaultModel": selected[1]}
    require(len(encode(chosen)) <= MAX_JSON, "custom")
    result = probe(*selected)
    if result != "answered":
        return result
    check_agent(agent, ident, request)
    require(snapshot(directory) == (token, state, name, saved, settings), "changed")
    if selected != saved:
        previous = {"providers": {name: provider(*saved)}} if saved else {}
        publish(directory, "models.json", {"providers": {name: candidate}}, previous)
    if settings != chosen:
        publish(directory, "settings.json", chosen, settings)
    final = snapshot(directory)
    require(final[1:] == ("saved", name, selected, chosen), "changed")
    return f"answered {final[0]}"


def provider_main():
    os.umask(0o077)
    try:
        raw = sys.stdin.buffer.read(16385)
        require(len(raw) <= 16384)
        binding, request = parse(raw)
        home, path = check_account(binding)
        root = os.open("/", DIRECTORY)
        try:
            with (folder(root, home.relative_to("/"), trusted_home=True) as fd,
                  folder(fd, path / "state/agents" / binding["id"]) as agent,
                  folder(agent, "home/.pi/agent") as directory):
                result = connect_agent(agent, binding["id"], directory, request)
        finally:
            os.close(root)
    except Rejected as exc:
        result = exc.args[0]
    except Exception:
        result = "data"
    print(result)
