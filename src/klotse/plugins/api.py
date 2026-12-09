"""The public plugin API.

A plugin adds information and commands to Klotse without being part of it. It can

* add **columns** to the resource lists: declare `Column`s and fill them in `enrich()`;
* add **actions** to the right-click menu of resources: declare `Action`s and do the work in `run()`;
* add **cards** to the cluster Overview (a total cost, say): declare `OverviewCard`s and compute them in `overview()`;
* add **metric sources** to the Usage history window (cloud metrics, say): declare `MetricSource`s and read them in `metrics()`.

All of these run on a worker thread, so they may use the network, and neither may touch Qt. Klotse caches column values per
resource and only asks again for new resources, or after `refresh_s` seconds when the values go stale.

A minimal plugin (a .py file in the plugins folder, or any importable module):

    from klotse.plugins import Action, Column, Copy, Plugin

    class NodeZone(Plugin):
        id = "node-zone"
        name = "Node zone"
        description = "Shows the availability zone of every node."
        columns = (Column("zone", "Zone"),)
        actions = (Action("copy", "Copy zone"),)

        def zone(self, resource):
            return ((resource.raw.get("metadata") or {}).get("labels") or {}).get("topology.kubernetes.io/zone")

        def enrich(self, request):
            return {r.key: {"zone": self.zone(r)} for r in request.resources}

        def run(self, request):
            return Copy("\\n".join(str(self.zone(r)) for r in request.resources))

    plugin = NodeZone()          # Klotse looks for a module-level `plugin` (an instance) or `register()`

Plugins run with the user's permissions and see everything Klotse shows, so they are off until enabled in
Preferences -> Plugins. A problem (an exception) is shown to the user and, for columns, the plugin is retried after a pause.
"""
import re
from dataclasses import dataclass, field

API_VERSION = 15  # 15: Go-backed PersistentVolume reads in enrichment requests. 14: Plugin.cloud (one Cloud setting per cluster, owned by Klotse). 13: metric sources (extra series in Usage history, read by metrics()). 12: process_environment (variables for the kubectl, helm and terminal processes of a cluster). 11: cluster sources (Add clusters from the cloud). 10: plugin column presets. 9: enrichment receives the cluster ApiClient factory. 8: required manifests and deferred asynchronous loading. 7: password settings. 1: columns. 2: actions. 3: enrich() can warn, a cache folder. 4: multi-line settings. 5: Overview cards. 6: cluster settings.

_ID = re.compile(r"[a-z0-9][a-z0-9_-]*")


def valid_id(value):
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def column_attr(plugin_id, key):
    """The attribute name a plugin column has in tables, layouts and the Columns dialog."""
    return f"plugin:{plugin_id}:{key}"


@dataclass(frozen=True)
class Column:
    """A column a plugin adds to tables of `kinds`.

    key     unique within the plugin; the key `enrich()` returns values under
    title   the column heading
    kinds   resource kinds as the tables name them: "Node", "Pod", "Deployment", ...
    format  optional callable(value) -> str for display only; sorting uses the raw value (numbers stay numbers)
    """

    key: str
    title: str
    kinds: tuple = ("Node",)
    format: object = None
    presets: tuple = ()  # named table presets this column contributes to, e.g. ("AWS", "Core")


@dataclass(frozen=True)
class Action:
    """An entry a plugin adds to the right-click menu of resources of `kinds`.

    key        unique within the plugin; passed back in `request.action`
    title      the menu text
    kinds      resource kinds: "Node", "Pod", "Deployment", ...
    multi      also offered when several rows are selected (then `request.resources` has all of them)
    confirm    text for a Yes/No question asked before `run()` (default answer No); None = no question
    dangerous  the action changes the cluster or something outside it: it is marked in the menu and always asks first
    """

    key: str
    title: str
    kinds: tuple = ("Node",)
    multi: bool = False
    confirm: str = None
    dangerous: bool = False


@dataclass(frozen=True)
class OverviewCard:
    """A card a plugin adds to the cluster Overview, under the built-in ones. `overview()` returns its value."""

    key: str
    title: str


@dataclass(frozen=True)
class MetricSeries:
    """One series of a `MetricSource`: a chart in the Usage history window. `unit` is shown after each value ("%", "bytes/s")."""

    key: str
    title: str
    unit: str = ""


@dataclass(frozen=True)
class MetricSource:
    """A source of usage history a plugin adds to the Usage history window of resources of `kinds` (one resource at a
    time), next to metrics-server and Prometheus. `series` are `MetricSeries`; `metrics()` returns their points."""

    key: str
    title: str
    kinds: tuple = ("Node",)
    series: tuple = ()


MAX_METRIC_SERIES = 16  # series one MetricSource may declare


def check_metric_source(source):
    """ValueError when a MetricSource is not usable: no kinds or series, too many series, or keys that are empty or repeated."""
    if not isinstance(source.kinds, tuple) or not source.kinds or not all(isinstance(k, str) and k for k in source.kinds):
        raise ValueError(f"metric source {source.key!r}: kinds must be a non-empty tuple such as ('Node',)")
    if not isinstance(source.series, tuple) or not source.series or len(source.series) > MAX_METRIC_SERIES:
        raise ValueError(f"metric source {source.key!r}: series must be a tuple of 1 to {MAX_METRIC_SERIES} MetricSeries")
    if not all(isinstance(s, MetricSeries) and all(isinstance(v, str) for v in (s.key, s.title, s.unit)) for s in source.series):
        raise ValueError(f"metric source {source.key!r}: series must be MetricSeries with text key, title and unit")
    keys = [s.key for s in source.series]
    if not all(keys) or len(keys) != len(set(keys)):
        raise ValueError(f"metric source {source.key!r}: series keys must be non-empty and unique")


@dataclass(frozen=True)
class Setting:
    """A setting the Plugins dialog shows for a plugin. kind is "text" (one line), "note" (no value: its label is shown as a large warning box), "password" (one line, typed text hidden;
    stored like the others, in the settings file), "multiline" (a text box for lists, one entry per line) or "bool"; values reach `enrich()` and `run()` in `request.settings` (defaults filled in)."""

    key: str
    label: str
    default: object = ""
    kind: str = "text"
    help: str = ""
    pattern: str = ""  # cluster settings only: a regular expression a non-empty text value must match completely
    section: str = ""  # optional heading in plugin preferences


@dataclass
class ResourceInfo:
    """One resource handed to a plugin: its identity and the full manifest (read it, do not modify it)."""

    name: str
    namespace: str
    raw: dict = field(repr=False)

    @property
    def key(self):
        """The key `enrich()` returns this resource's values under: "name", or "namespace/name" when namespaced."""
        return f"{self.namespace}/{self.name}" if self.namespace else self.name

    @property
    def uid(self):
        return ((self.raw or {}).get("metadata") or {}).get("uid") or ""


@dataclass
class EnrichRequest:
    """What `enrich()` receives. `cache_dir` is a folder the plugin may keep files in (it may not exist yet; create it
    when needed); `warn(text)` reports a problem that does not stop the plugin from returning what it has (shown in the
    Plugins page; the plugin's values are still used)."""

    plugin_id: str
    kind: str
    context: str  # the kubeconfig context the resources come from
    resources: list
    settings: dict
    cache_dir: object = None
    warnings: list = field(default_factory=list)
    api_client: object = None  # optional callable: cluster ApiClient, used only on the enrichment worker
    read_persistent_volume: object = None  # optional callback returning a serialized PV manifest

    def warn(self, text):
        if text not in self.warnings:
            self.warnings.append(text)


@dataclass
class OverviewRequest:
    """What `overview()` receives: every node of the cluster (`ResourceInfo`s with their manifests). `cache_dir` and
    `warn(text)` work as in `EnrichRequest`."""

    plugin_id: str
    context: str
    nodes: list
    settings: dict
    cache_dir: object = None
    warnings: list = field(default_factory=list)

    def warn(self, text):
        if text not in self.warnings:
            self.warnings.append(text)


@dataclass
class MetricsRequest:
    """What `metrics()` receives: the `source` key, the resources of `kind` (one today) and the time range `start` to
    `end` (Unix seconds) with the wanted spacing `step` (seconds). `cache_dir`, `api_client` and `warn(text)` work as in
    `EnrichRequest`."""

    plugin_id: str
    source: str
    kind: str
    context: str
    resources: list
    settings: dict
    start: float
    end: float
    step: float
    cache_dir: object = None
    warnings: list = field(default_factory=list)
    api_client: object = None

    def warn(self, text):
        if text not in self.warnings:
            self.warnings.append(text)


@dataclass
class ActionRequest:
    """What `run()` receives. `log(line)` writes a progress line to Klotse's Logs & activity (safe from the worker
    thread); `api_client()` gives a `kubernetes.client.ApiClient` for this cluster; `kubectl` is the start of a kubectl
    command line for it (explicit --context, and --kubeconfig when one is selected) for use in a `Terminal` result."""

    plugin_id: str
    action: str
    kind: str
    context: str
    resources: list
    settings: dict
    log: object = None
    api_client: object = None
    kubectl: tuple = ()
    cache_dir: object = None


# ---- what run() may return (one result or a list of them; None for nothing) -----------------------------
@dataclass(frozen=True)
class Message:
    """Tell the user something: the status bar, or a dialog for level "warning" and "error"."""

    text: str
    level: str = "info"


@dataclass(frozen=True)
class Copy:
    """Put text on the clipboard."""

    text: str


@dataclass(frozen=True)
class OpenUrl:
    """Open an http(s) address in the default browser."""

    url: str


@dataclass(frozen=True)
class ShowText:
    """Show text in a read-only tab of the Logs & activity dock."""

    title: str
    text: str


@dataclass(frozen=True)
class Terminal:
    """Run a command in the user's terminal, like Shell and Attach do. argv is a list of strings."""

    argv: tuple


@dataclass(frozen=True)
class Reload:
    """Reload the open lists of these kinds, e.g. after the action changed something."""

    kinds: tuple = ()


# ---- clusters from a cloud account (Add clusters from the cloud): the plugin lists them and writes their credentials ---------
class CloudError(Exception):
    """A cloud CLI is missing, failed, or answered with something that cannot be used. The message is safe to show."""


SAFE_CLUSTER_VALUE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@()-]{0,199}")  # names, ids, groups, profiles, projects


def checked_value(value, pattern, what):
    """The value stripped, or "" when empty; CloudError when it has characters the cloud's names and ids never have."""
    value = str(value or "").strip()
    if value and not pattern.fullmatch(value):
        raise CloudError(f"{what} has characters that are not allowed: {value[:40]!r}")
    return value


@dataclass(frozen=True)
class ClusterField:
    """A value the listing needs (region, project, ...), shown in the Add clusters dialog."""
    key: str
    label: str
    required: bool = False


@dataclass(frozen=True)
class ClusterSource:
    """A kind of cluster a plugin lists in Add clusters from the cloud (for example EKS). `fields` are the scope it needs."""
    key: str
    title: str
    fields: tuple = ()


@dataclass(frozen=True)
class ClusterRef:
    """A cluster found by a listing. `ref` is what the cloud's CLI needs to name it (the name, or an OCID)."""
    name: str
    ref: str
    location: str = ""
    group: str = ""
    state: str = ""


def read_ini_file(path):
    """The parsed INI file (AWS and OCI config files), or None when it is missing or unreadable. Interpolation is off."""
    import configparser

    parser = configparser.ConfigParser(interpolation=None)
    try:
        with open(path, encoding="utf-8") as handle:
            parser.read_file(handle)
    except (OSError, UnicodeDecodeError, configparser.Error):
        return None
    return parser


ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")  # a variable name every shell and Windows accept


def parse_environment(text):
    """{NAME: value} from a multi-line setting with one NAME=value per line (empty lines and lines starting with # are
    skipped; the value is everything after the first =, spaces around it removed). A leading `export ` is ignored and a
    value wrapped in matching quotes loses them, so AWS_ENDPOINT_URL="http://localhost:4566" works as typed.
    ValueError names a line that is not one, without repeating its value."""
    found = {}
    for number, line in enumerate(str(text or "").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        name, equals, value = line.partition("=")
        name = name.strip()
        if not equals or not ENV_NAME.fullmatch(name):
            raise ValueError(f"line {number} is not NAME=value")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        found[name] = value
    return found


def env_value(env, *names):
    """The first of these environment variables that is set (stripped), else ""."""
    for name in names:
        value = (env.get(name) or "").strip()
        if value:
            return value
    return ""


class Plugin:
    """Base class for plugins. Set the class attributes and override `enrich` and/or `run`."""

    id = ""  # lower case letters, digits, "-" and "_"
    name = ""
    description = ""
    version = ""
    requires_api = 1  # the lowest API_VERSION that has everything this plugin uses
    columns = ()  # Column objects
    actions = ()  # Action objects
    overview_cards = ()  # OverviewCard objects
    settings = ()  # Setting objects
    cluster_settings = ()  # Setting objects (text only) the user sets for each cluster, from the cluster list's menu; they reach
    #                        `request.settings` for that cluster only, next to `settings`; empty = not set for the cluster
    cloud = ""  # API 14: "aws", "azure", "gcp" or "oci" for a cloud's plugin. Its cluster settings then appear in the one
    #             Cloud settings dialog, and `request.settings["cloud"]` for a cluster is the cloud the user chose for it
    #             ("auto" when not chosen: check the nodes themselves, for example their providerID)
    refresh_s = None  # ask again for known resources after this many seconds; None = once per resource
    overview_refresh_s = 300  # compute the Overview cards again after this many seconds (the last values stay shown)

    def enrich(self, request):
        """Return {resource.key: {column key: value}} for the resources in `request`. Runs on a worker thread."""
        return {}

    def overview(self, request):
        """Return {card key: text or number} for the cluster Overview, from `request.nodes`; a card whose key is missing
        (or None) is not shown, so a plugin that does not apply to this cluster returns {}. Runs on a worker thread."""
        return {}

    metric_sources = ()  # MetricSource objects: extra sources in the Usage history window (API 13)

    def metrics(self, request):
        """Return {resource.key: {series key: [(unix seconds, number), ...]}} for the `MetricsRequest`, about one point per
        `request.step` between `request.start` and `request.end`. Runs on a worker thread; no Qt here. Unknown series,
        points that are not two finite numbers and points past the limit are left out."""
        return {}

    def applies(self, action, resource):
        """Whether `action` is offered for this resource. Called on the GUI thread each time a menu opens, so it must
        be fast and use only the resource itself (no network, no files)."""
        return True

    def run(self, request):
        """Do the action in `request` (an ActionRequest). Runs on a worker thread. Return results (see above)."""
        return None

    def process_environment(self, context, settings):
        """Return {NAME: value} to add to the environment of the kubectl and helm commands and the terminals Klotse starts for
        the cluster `context` (`settings` are the plugin's, with that cluster's). Called on the GUI thread each time such a
        process starts, so it must be fast and use only the settings (no network, no files). Not used for the connection
        Klotse itself makes to the cluster. An empty value is passed as an empty variable; leave a name out to not set it."""
        return {}

    cluster_sources = ()  # ClusterSource objects: kinds of cluster this plugin lists in Add clusters from the cloud

    def cluster_defaults(self, source, env):
        """Scope values for `source` from the local CLI configuration (the dialog offers them; the user can change them). {} if none."""
        return {}

    def list_clusters(self, source, scope, run):
        """Return [ClusterRef] for the clusters of `source` in `scope` (a dict of the source's field values). `run(argv, env=None)`
        runs one CLI and returns its standard output, raising CloudError on failure. Runs on a worker thread; no Qt here."""
        raise CloudError(f"{self.name or self.id} does not list clusters")

    def cluster_credentials(self, source, cluster, scope, target, run):
        """Write the kubeconfig entry of `cluster` into the file `target` (a private temporary file Klotse merges afterwards),
        by running the cloud's own CLI with `run`. Runs on a worker thread."""
        raise CloudError(f"{self.name or self.id} does not write cluster credentials")
