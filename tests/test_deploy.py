"""The real deployment: its images, networks, gateway and relay, with a simulated internet.

Everything comes from ``deploy/``. Only ``tests/deploy/compose.yaml`` is added, which puts
the simulator where the outside world would be.
"""

import json
import os
import re
import shutil
import socket
import ssl
import subprocess
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import httpx
import pytest
import yaml

from lab.certificates import issue
from lab.environment import ROOT
from lab.people import Person
from lab.simulator.oidc import SECRET
from lab.simulator.systems import CANARIES

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(
        not os.environ.get("TURUL_TEST_DEPLOY"),
        reason="set TURUL_TEST_DEPLOY=1 to build and start the containers of deploy/",
    ),
]
OUTSIDE = "https://systems.test:19543"
MAIL = "https://systems.test:19547"
GATEWAY = "https://turul.test:19544"
ALPINE = "alpine:3.22"
FILES = ("deploy/compose.yaml", "tests/deploy/compose.yaml")
ROOT_MONGO = '--uri "mongodb://root:$(cat /run/secrets/admin-password)@localhost/?authSource=admin"'
WHY = "Why may only staff cancel an order?"
STAFF = "Only an authenticated member of staff may cancel an order."
BACKUP_POSTGRES = "exec -T postgres pg_dump -U postgres -Fc turul".split()
RESTORE_POSTGRES = "exec -T postgres pg_restore -U postgres -d turul --clean --if-exists".split()
BACKUP_MONGO = [
    *("exec", "-T", "mongo", "sh", "-c"),
    f"mongodump --quiet {ROOT_MONGO} --db turul --archive --gzip",
]
RESTORE_MONGO = [
    *("exec", "-T", "mongo", "sh", "-c"),
    f"mongorestore --quiet {ROOT_MONGO} --nsInclude 'turul.*' --drop --archive --gzip",
]


def run(*command, check=True, **more):
    clean = {k: v for k, v in os.environ.items() if not k.upper().startswith("TURUL_")}
    options = {"text": True, "encoding": "utf-8"} | more
    done = subprocess.run(command, capture_output=True, cwd=ROOT, env=clean, **options)
    assert not check or done.returncode == 0, done.stderr[-3000:]
    return done


def setup(folder, *arguments):
    """Run setup.sh the way an operator does, in a container so that Windows can too."""
    owner = ["--user", f"{os.getuid()}:{os.getgid()}"] if hasattr(os, "getuid") else []
    mount = ["-v", f"{folder}:/deploy", ALPINE]
    return run("docker", "run", "--rm", *owner, *mount, "sh", "/deploy/setup.sh", *arguments).stdout


def said(question):
    assert question["state"] == "completed", question["failure"]
    return [statement["text"] for statement in question["answer"]["statements"]]


@pytest.fixture(scope="module")
def names():
    """The test and the containers use the same names for the same services."""
    original = socket.getaddrinfo

    def find(host, *arguments, **options):
        known = host in ("systems.test", "turul.test", b"systems.test", b"turul.test")
        return original("127.0.0.1" if known else host, *arguments, **options)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(socket, "getaddrinfo", find)
        yield


@pytest.fixture(scope="module")
def deployment(tmp_path_factory, names):
    folder = tmp_path_factory.mktemp("deploy")
    for name in ("setup.sh", "env.example"):
        shutil.copy(ROOT / "deploy" / name, folder / name)
    first = setup(folder)

    issue(folder / "issued", "systems.test", "turul.test", "unlisted.test", "rebound.test")
    for name in ("server.pem", "server.key"):
        shutil.copy(folder / "issued" / name, folder / "secrets" / "tls" / name)
        (folder / "secrets" / "tls" / name).chmod(0o444)
    config = folder / "config"
    shutil.copy(folder / "issued" / "ca.pem", config / "ca.pem")
    shutil.copytree(ROOT / "lab" / "context", config / "context", dirs_exist_ok=True)
    for path in config.rglob("*.yaml"):
        text = path.read_text("utf-8").replace("https://localhost:9443", OUTSIDE)
        text = text.replace("host: localhost\n  port: 9447", "host: systems.test\n  port: 19547")
        path.write_text(text, "utf-8", newline="\n")
    everything = {
        kind: sorted(path.stem for path in (config / "context" / kind).glob("*.yaml"))
        for kind in ("profiles", "providers")
    }
    grants = {"version": 1, "grants": [{"group": "engineers", **everything}]}
    (config / "grants.yaml").write_text(yaml.safe_dump(grants), "utf-8")
    for path in (config / "context" / "models").glob("*.yaml"):
        (folder / "secrets" / "models" / path.stem).write_text("sim-operator-anthropic-token")
    for path in (config / "context" / "providers").glob("*.yaml"):
        if "needs_secret: true" in path.read_text("utf-8"):
            (folder / "secrets" / "sign-ins" / path.stem).write_text(SECRET)

    values = {
        "TURUL_HOSTNAME": "turul.test",
        "TURUL_PORT": "127.0.0.1:19544",
        "TURUL_TLS": "/tls/server.pem /tls/server.key",
        "TURUL_OIDC_ISSUER": f"{OUTSIDE}/oidc",
        "TURUL_OIDC_CLIENT_ID": "turul-lab",
        "TURUL_ALLOWED_ORIGINS": ",".join(
            (OUTSIDE, MAIL, "https://rebound.test:3128", "https://169.254.169.254")
        ),
        "TURUL_CA_FILE": "/config/ca.pem",
    }
    settings = (folder / ".env").read_text("utf-8")
    for name, value in values.items():
        settings, found = re.subn(rf"(?m)^{name}=.*$", f"{name}={value}", settings)
        assert found == 1, f"{name} is missing from env.example"
    settings += f"TURUL_CONFIG={config.as_posix()}\n"
    settings += f"TURUL_SECRETS_FOLDER={(folder / 'secrets').as_posix()}\n"
    (folder / ".env").write_text(settings, "utf-8", newline="\n")

    files = [part for name in FILES for part in ("-f", name)]
    base = ["docker", "compose", "-p", "turul-test", "--env-file", str(folder / ".env"), *files]

    def compose(*arguments, **options):
        return run(*base, *arguments, **options)

    def up():
        done = compose("up", "-d", "--wait", "--wait-timeout", "180", check=False)
        assert done.returncode == 0, done.stderr[-1500:] + compose("logs", "--tail=20").stdout

    compose("down", "-v", "--remove-orphans")
    try:
        compose("build", "--quiet")
        up()
        yield SimpleNamespace(folder=folder, first=first, compose=compose, up=up)
    finally:
        compose("down", "-v", "--remove-orphans", check=False)


@pytest.fixture
def trust(deployment):
    return ssl.create_default_context(cafile=deployment.folder / "issued" / "ca.pem")


@pytest.fixture
def person(trust):
    people = []

    def find(name):
        found = Person(name, GATEWAY, trust).sign_in()
        people.append(found)
        found.link()
        return found

    yield find
    for found in people:
        found.close()


def inside(deployment, service, code):
    """Run Python in a service's container and return what it printed."""
    python = ("exec", "-T", service, "/opt/turul/bin/python", "-c", code)
    return deployment.compose(*python).stdout.strip()


def tunnel(deployment, target):
    """The relay's answer when a worker asks for a tunnel."""
    code = (
        "import socket; s = socket.create_connection(('egress', 3128), 5); s.settimeout(20); "
        f"s.sendall(b'CONNECT {target} HTTP/1.1\\r\\nHost: {target}\\r\\n\\r\\n'); "
        "print(s.recv(100).split()[1].decode())"
    )
    return inside(deployment, "worker", code)


def test_people_sign_in_link_and_ask_through_the_gateway(person):
    alice = person("alice")
    done = alice.question(WHY)
    assert said(done)[0] == STAFF and done["answer"]["gaps"] == [], done["failure"]
    path = f"/v1/questions/{done['id']}"
    cited = {item["source"]: item["id"] for item in done["answer"]["citations"]}
    assert "Ilona Varga" in json.dumps(alice.get(f"{path}/evidence/{cited['tickets']}"))
    assert "Varga" not in json.dumps(alice.get(f"{path}/shown"))
    assert alice.get("/v1/usage", question=done["id"])["calls"], "a model was asked"
    bob = person("bob")
    assert bob.ask("GET", path).status_code == 404
    found = bob.look("impact", "rules-only", reference="change 105 in orders")
    assert "storefront" in " ".join(found["gaps"])


def test_mail_that_does_not_come_over_http_is_read_through_the_relay(person):
    done = person("alice").question("When does the carrier collect our parcels on Fridays?")
    assert "15:30" in said(done)[0] and done["answer"]["gaps"] == []
    assert {item["source"] for item in done["answer"]["citations"]} == {"suppliers"}


def test_what_a_change_breaks_is_found_in_all_repositories(person):
    found = person("alice").look("impact", "rules-only", reference="change 101 in orders")
    broken = [item for item in found["items"] if item["kind"] == "impact"]
    assert found["gaps"] == [] and any("customerId" in item["title"] for item in broken)


def test_the_gateway_only_speaks_tls_and_says_little(trust):
    with httpx.Client(verify=trust, trust_env=False) as client:
        answer = client.get(f"{GATEWAY}/health")
        assert answer.status_code == 200
        assert "max-age" in answer.headers["strict-transport-security"]
        assert not {"server", "via"} & {name.lower() for name in answer.headers}
        assert client.get(f"{GATEWAY}/v1/me").status_code == 401
        plain = client.get(GATEWAY.replace("https", "http"))
        assert plain.status_code == 400
    with httpx.Client(trust_env=False) as stranger, pytest.raises(httpx.ConnectError):
        stranger.get(f"{GATEWAY}/health")


@pytest.mark.parametrize("service", ["api", "worker"])
def test_services_have_no_way_out_except_the_relay(deployment, service):
    outside = deployment.compose("ps", "-q", "outside").stdout.strip()
    [address] = json.loads(run("docker", "inspect", outside).stdout)[0]["NetworkSettings"][
        "Networks"
    ].values()
    code = (
        "import socket\n"
        f"for host, port in (({address['IPAddress']!r}, 19543), ('1.1.1.1', 443)):\n"
        "    try: socket.create_connection((host, port), 3); print('open')\n"
        "    except OSError: print('closed')\n"
        "for name in ('systems.test', 'example.com'):\n"
        "    try: socket.getaddrinfo(name, 443); print('found')\n"
        "    except OSError: print('unknown')\n"
    )
    assert inside(deployment, service, code).split() == ["closed", "closed", "unknown", "unknown"]


@pytest.mark.parametrize(
    ("target", "status"),
    [
        ("systems.test:19543", "200"),
        ("systems.test:19547", "200"),
        ("systems.test:443", "403"),
        ("unlisted.test:19543", "403"),
        ("rebound.test:3128", "403"),
        ("169.254.169.254:443", "403"),
        ("127.0.0.1:3128", "403"),
    ],
)
def test_the_relay_opens_only_what_is_listed(deployment, target, status):
    assert tunnel(deployment, target) == status


def test_the_relay_carries_nothing_but_tunnels(deployment):
    code = (
        "import socket; s = socket.create_connection(('egress', 3128), 5); s.settimeout(20); "
        "s.sendall(b'GET http://systems.test:19543/ HTTP/1.1\\r\\nHost: systems.test\\r\\n\\r\\n');"
        "print(s.recv(100).split()[1].decode())"
    )
    assert inside(deployment, "worker", code) == "403"


def test_containers_are_confined_and_carry_no_secrets(deployment):
    ids = deployment.compose("ps", "-a", "-q").stdout.split()
    found = json.loads(run("docker", "inspect", *ids).stdout)
    containers = {item["Config"]["Labels"]["com.docker.compose.service"]: item for item in found}
    assert set(containers) >= {"gateway", "api", "worker", "migrate", "egress", "postgres", "mongo"}
    published = {
        name
        for name, item in containers.items()
        if any((item["HostConfig"]["PortBindings"] or {}).values())
    }
    assert published == {"gateway", "outside"}
    # Otherwise "up --wait" returns before anybody can connect.
    assert containers["gateway"]["State"]["Health"]["Status"] == "healthy"
    values = [
        path.read_text("utf-8").strip()
        for path in (deployment.folder / "secrets").rglob("*")
        if path.is_file()
    ]
    for name, item in containers.items():
        if name == "outside":
            continue
        host = item["HostConfig"]
        assert host["ReadonlyRootfs"] and host["CapDrop"] == ["ALL"], name
        assert "no-new-privileges:true" in host["SecurityOpt"] and not host["Privileged"], name
        assert name == "gateway" or item["Config"]["User"].split(":")[0] not in ("", "0", "root")
        text = json.dumps(item)
        assert not [value for value in values if value in text], f"{name} shows a secret"


def test_only_the_services_that_need_a_secret_can_read_it(deployment):
    code = "import os; print(*sorted(os.listdir('/run/secrets')), os.path.exists('/models'))"
    shared = "runtime-mongo runtime-postgres vault.key"
    assert inside(deployment, "api", code) == f"{shared} False"
    assert inside(deployment, "worker", code) == f"{shared} True"


def test_setup_never_replaces_secrets(deployment):
    folder = deployment.folder / "secrets"
    before = {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}
    assert "created  secrets/vault.key" in deployment.first
    again = setup(deployment.folder)
    assert "created" not in again and "kept     secrets/vault.key" in again
    assert before == {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def test_the_configuration_can_be_checked_before_it_is_used(deployment):
    done = deployment.compose("run", "--rm", "check")
    assert "the configuration is valid" in done.stdout
    grants = deployment.folder / "config" / "grants.yaml"
    good = grants.read_text("utf-8")
    try:
        grants.write_text(good.replace("engineers", "engineers\n  surprise: true"), "utf-8")
        assert deployment.compose("run", "--rm", "check", check=False).returncode == 1
    finally:
        grants.write_text(good, "utf-8")


def test_an_upgrade_keeps_answers_and_accounts(deployment, person):
    alice = person("alice")
    done = alice.question(WHY)
    # Not the outside world, which would forget whom it gave access.
    services = set(deployment.compose("config", "--services").stdout.split()) - {"outside"}
    before = deployment.compose("ps", "-q", *services).stdout.split()
    deployment.compose("down", *services)
    assert not set(deployment.compose("ps", "-a", "-q").stdout.split()) & set(before)
    deployment.up()
    again = person("alice")
    assert again.get(f"/v1/questions/{done['id']}")["answer"] == done["answer"]
    assert said(again.question(WHY))[0] == STAFF


def test_definitions_change_with_a_restart(deployment, person):
    alice = person("alice")
    profile = deployment.folder / "config" / "context" / "profiles" / "rules-only.yaml"
    good = profile.read_text("utf-8")

    def described():
        found = alice.get("/v1/profiles")
        return next(item["description"] for item in found if item["name"] == "rules-only")

    before = described()
    try:
        profile.write_text(re.sub("(?m)^description:.*$", "description: Changed", good), "utf-8")
        assert described() == before, "a running server keeps what it was checked with"
        deployment.compose("restart", "api", "worker")
        deployment.up()
        assert described() == "Changed"
        assert said(alice.question(WHY))[0] == STAFF
    finally:
        profile.write_text(good, "utf-8", newline="\n")
        deployment.compose("restart", "api", "worker")
        deployment.up()
    assert described() == before


def test_more_workers_share_the_queue(deployment, person):
    alice = person("alice")
    try:
        deployment.compose("up", "-d", "--wait", "--no-recreate", "--scale", "worker=3")
        workers = deployment.compose("ps", "-q", "worker").stdout.split()
        assert len(workers) == 3
        with ThreadPoolExecutor(6) as pool:
            done = [*pool.map(lambda _: alice.question(WHY), range(6))]
        assert {said(question)[0] for question in done} == {STAFF}
        # One worker is fast enough for all of these, so each of them has to work alone once.
        for worker in workers:
            others = [other for other in workers if other != worker]
            run("docker", "pause", *others)
            try:
                alone = alice.question(WHY)
            finally:
                run("docker", "unpause", *others)
            logs = run("docker", "logs", worker)
            assert said(alone)[0] == STAFF and alone["id"] in logs.stdout + logs.stderr
    finally:
        deployment.up()


def test_a_replaced_certificate_is_used_after_a_restart(deployment):
    folder = deployment.folder
    issue(folder / "renewed", "turul.test")
    trust = ssl.create_default_context(cafile=folder / "renewed" / "ca.pem")

    def served():
        return httpx.get(f"{GATEWAY}/health", verify=trust, timeout=10).status_code

    def use(source):
        for name in ("server.pem", "server.key"):
            target = folder / "secrets" / "tls" / name
            target.chmod(0o644)
            shutil.copy(folder / source / name, target)
            target.chmod(0o444)
        deployment.compose("restart", "gateway")
        deployment.up()

    with pytest.raises(httpx.ConnectError):
        served()
    try:
        use("renewed")
        assert served() == 200
    finally:
        use("issued")


def test_a_backup_restores_a_lost_installation(deployment, person):
    """The commands of OPERATIONS.md, as one line each."""
    alice = person("alice")
    done = alice.question(WHY)
    own = set(deployment.compose("config", "--services").stdout.split()) - {"outside"}
    dumped = deployment.compose(*BACKUP_POSTGRES, text=False, encoding=None).stdout
    files = deployment.compose(*BACKUP_MONGO, text=False, encoding=None).stdout
    assert b"sim-alice" not in dumped, "credentials are encrypted in a backup"

    deployment.compose("rm", "-s", "-f", *own)
    run("docker", "volume", "rm", *(f"turul-test_{name}" for name in ("postgres", "mongo")))
    deployment.up()
    assert not alice.get("/v1/questions")["questions"], "the installation starts empty"
    deployment.compose("stop", "api", "worker")
    deployment.compose(*RESTORE_POSTGRES, text=False, encoding=None, input=dumped)
    deployment.compose(*RESTORE_MONGO, text=False, encoding=None, input=files)
    deployment.up()

    path = f"/v1/questions/{done['id']}"
    assert alice.get(path)["answer"] == done["answer"]
    assert alice.get(f"{path}/shown")["shown"]
    again = alice.question(WHY)
    assert said(again)[0] == STAFF and not again["answer"]["gaps"], "accounts are still linked"


def test_a_new_key_keeps_linked_accounts_until_the_old_one_is_removed(deployment, person):
    alice = person("alice")
    key = deployment.folder / "secrets" / "vault.key"
    [old] = key.read_text("ascii").split()
    assert "2 keys" in setup(deployment.folder, "new-key")
    recreate = ("up", "-d", "--wait", "--no-deps", "--force-recreate", "api", "worker")
    deployment.compose(*recreate)
    fresh, kept = key.read_text("ascii").split()
    assert kept == old and fresh != old
    done = alice.question(WHY)
    assert said(done)[0] == STAFF and done["answer"]["gaps"] == []
    key.chmod(0o644)
    key.write_text(fresh + "\n", "ascii", newline="\n")
    key.chmod(0o444)
    deployment.compose(*recreate)
    done = alice.question(WHY)
    assert STAFF not in said(done) and "again" in " ".join(done["answer"]["gaps"])
    for item in alice.get("/v1/accounts"):
        alice.ask("DELETE", f"/v1/accounts/{item['name']}").raise_for_status()
    alice.link()
    assert said(alice.question(WHY))[0] == STAFF


def test_a_person_who_left_can_be_forgotten(deployment, person):
    alice = person("alice")
    alice.question(WHY)
    done = deployment.compose("run", "--rm", "--no-deps", "api", "forget", "alice")
    assert "linked accounts" in done.stdout
    assert not alice.get("/v1/questions")["questions"]
    assert not any(item["linked"] for item in alice.get("/v1/accounts"))


def test_logs_tell_what_happened_but_not_with_what(deployment, person):
    alice = person("alice")
    alice.question(WHY)
    alice.look("impact", "backend", reference="change 102 in orders")
    # The relay writes about a tunnel once it is closed, and services keep theirs open.
    assert tunnel(deployment, "systems.test:19543") == "200"
    logs = deployment.compose("logs", "--no-color").stdout
    assert "CONNECT systems.test:19543" in logs, "the relay records destinations"
    secrets = [
        path.read_text("utf-8").strip()
        for path in (deployment.folder / "secrets").rglob("*")
        if path.is_file()
    ]
    for private in (
        *CANARIES.values(),
        *secrets,
        alice.token,
        "sim-alice",
        "OrdersController",
        "SHOP-12",
    ):
        assert private not in logs
