import json
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from hub.config import Config
from hub.google import Book, GoogleAPI
from hub.models import StorageUnavailable
from hub.schema import AUTH_TABS, SYSTEM_TABS
from scripts import local


def profile() -> local.Installation:
    return local.Installation(environment=uuid4(), owner=uuid4(), username="owner", spreadsheet="fake_id-1")


def test_sheet_url_and_id():
    for value in ("fake_id-1", "https://docs.google.com/spreadsheets/d/fake_id-1/edit#gid=0",
                  "https://docs.google.com/spreadsheets/u/1/d/fake_id-1/"):
        assert local.spreadsheet_id(value) == "fake_id-1"
    for value in ("", "https://example.test/spreadsheets/d/fake_id-1/edit",
                  "https://docs.google.com/document/d/fake/edit", "../wrong", "fake\nID"):
        with pytest.raises(ValueError):
            local.spreadsheet_id(value)


def test_local_files_and_environment_isolation(tmp_path, monkeypatch):
    path = tmp_path / "installation.json"
    first, other = profile(), profile()
    first.save(path)
    assert path.stat().st_mode & 0o077 == 0
    with pytest.raises(FileExistsError):
        other.save(path)
    assert local.Installation.model_validate_json(path.read_bytes()) == first
    assert first.owner != other.owner and first.environment != other.environment
    monkeypatch.setenv("DRIVE_ROOT_FOLDER_ID", "other")
    monkeypatch.setenv("FIREBASE_PROJECT_ID", "other")
    for key, value in first.environment_vars(tmp_path).items():
        monkeypatch.setenv(key, value)
    config = Config.from_env()
    assert config.creation_users == {first.owner}
    assert config.drive_root is None and config.auth_provider == "sheets"
    assert config.environment == str(first.environment)
    assert config.local_secrets == tmp_path / "oauth"
    assert not {"GOOGLE_APPLICATION_CREDENTIALS", "SYSTEM_SPREADSHEET_ID", "WORKSPACE_CREATOR_IDS",
                "FIREBASE_PROJECT_ID"} & local.web_env().keys()


def test_credential_permissions(tmp_path):
    for name in ("google-adc.json", "google-oauth.json"):
        path = tmp_path / name
        path.write_text(json.dumps({"type": "service_account"}))
        path.chmod(0o600)
    local.check_credentials(tmp_path)
    path.chmod(0o644)
    with pytest.raises(ValueError):
        local.check_credentials(tmp_path)


@pytest.mark.parametrize("cell", [{"boolValue": False}, {"numberValue": 0}, {"formulaValue": '=""'}])
def test_nonempty_sheet_refused_before_local_or_remote_write(tmp_path, cell):
    api = Mock(spec=GoogleAPI)
    api.request.return_value = {"sheets": [{
        "properties": {"sheetType": "GRID"},
        "data": [{"rowData": [{"values": [{"userEnteredValue": cell}]}]}],
    }]}
    book = Book(api, "synthetic", SYSTEM_TABS | AUTH_TABS)
    path = tmp_path / "installation.json"
    installation = profile()
    config = Config("google", str(installation.environment), local.ORIGIN, frozenset({installation.owner}))
    with pytest.raises(ValueError):
        local.setup(book, config, installation, path, False)
    assert not path.exists()
    assert api.request.call_count == 1 and api.request.call_args.args[0] == "GET"


class FakeSheets:
    def __init__(self):
        self.tabs = {0: "Sheet1"}
        self.data = {"Sheet1": []}
        self.fail_once = True
        self.writes = 0

    def request(self, method, url, **options):
        if method == "GET":
            ranges = options["params"].get("ranges")
            return {"sheets": [
                {"properties": {"sheetId": key, "title": name, "sheetType": "GRID"},
                 "data": [{"rowData": self.data[name]}]}
                for key, name in self.tabs.items() if not ranges or f"'{name}'" in ranges
            ]}
        self.writes += 1
        for step in options["json"]["requests"]:
            if "addSheet" in step:
                meta = step["addSheet"]["properties"]
                self.tabs[meta["sheetId"]] = meta["title"]
                self.data[meta["title"]] = []
            if "updateCells" in step:
                update = step["updateCells"]
                start = update["start"]
                index = start.get("rowIndex", 0)
                self.data[self.tabs[start["sheetId"]]][index:index+1] = update["rows"]
            if "appendCells" in step:
                append = step["appendCells"]
                self.data[self.tabs[append["sheetId"]]].extend(append["rows"])
        if self.fail_once:
            self.fail_once = False
            raise StorageUnavailable()
        return {}


def test_local_setup_recovers_and_does_not_reset_password(tmp_path: Path, monkeypatch):
    api = FakeSheets()
    book = Book(api, "synthetic", SYSTEM_TABS | AUTH_TABS)
    installation = profile()
    config = Config("google", str(installation.environment), local.ORIGIN, frozenset({installation.owner}))
    path = tmp_path / "installation.json"
    prompt = Mock(return_value=SecretStr("synthetic-test-password"))
    monkeypatch.setattr(local, "prompt_password", prompt)
    with pytest.raises(StorageUnavailable):
        local.setup(book, config, installation, path, False)
    recovered = local.Installation.model_validate_json(path.read_bytes())
    assert installation == recovered
    local.setup(book, config, recovered, path, False)
    assert len(book.rows("Users")) == len(book.rows("PasswordCredentials")) == 1
    writes = api.writes
    local.setup(book, config, recovered, path, False)
    assert api.writes == writes and prompt.call_count == 1
    foreign = Config("google", str(uuid4()), local.ORIGIN, frozenset({installation.owner}))
    with pytest.raises(ValueError):
        local.setup(book, foreign, recovered.model_copy(update={"environment": UUID(foreign.environment)}), path, True)
    assert api.writes == writes and prompt.call_count == 1
    local.setup(book, config, recovered, path, True)
    assert book.rows("PasswordCredentials")[0]["version"] == 2


@pytest.fixture
def doctor_env(tmp_path, monkeypatch):
    private = tmp_path / "local"
    private.mkdir(mode=0o700)
    monkeypatch.setattr(local, "PRIVATE", private)
    monkeypatch.setattr(local, "WEB", tmp_path)
    monkeypatch.setattr(local, "check_port", Mock())
    monkeypatch.setattr(local.shutil, "which", lambda binary: binary)
    for name in [".next/BUILD_ID", "node_modules/next/dist/bin/next"]:
        path = tmp_path / name
        path.parent.mkdir(parents=True)
        path.touch()
    (tmp_path / ".next/routes-manifest.json").write_text(json.dumps({
        "rewrites": {"afterFiles": [{"destination": "http://127.0.0.1:8000/api/v1/:path*"}]},
    }))
    for name, data in {
        "google-adc.json": {"type": "service_account", "token_uri": "https://oauth2.googleapis.com/token"},
        "google-oauth.json": {"web": {
            "client_id": "private-marker", "client_secret": "private-marker",
            "redirect_uris": [f"{local.ORIGIN}/api/v1/auth/storage/callback"],
        }},
    }.items():
        path = private / name
        path.write_text(json.dumps(data))
        path.chmod(0o600)
    installation = profile()
    installation.save(private / "installation.json")
    credentials = Mock()
    monkeypatch.setattr(local.service_account.Credentials, "from_service_account_info", credentials)
    api = Mock(spec=GoogleAPI)
    monkeypatch.setattr(local, "GoogleAPI", Mock(return_value=api))
    return installation, credentials, api


def test_doctor_local_uses_no_google_api(doctor_env, monkeypatch, capsys):
    installation, _, api = doctor_env
    monkeypatch.setattr(local.sys, "argv", ["./local", "doctor"])
    local.main()
    local.GoogleAPI.assert_not_called()
    api.request.assert_not_called()
    output = capsys.readouterr().out
    assert "--online" in output
    for marker in (installation.spreadsheet, str(installation.owner), "private-marker"):
        assert marker not in output


def test_doctor_empty_checkout_does_not_initialize(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(local, "PRIVATE", tmp_path / "missing")
    monkeypatch.setattr(local, "WEB", tmp_path)
    monkeypatch.setattr(local, "check_port", Mock(side_effect=OSError("private-marker")))
    monkeypatch.setattr(local.sys, "argv", ["./local", "doctor", "--online"])
    with pytest.raises(SystemExit) as error:
        local.main()
    assert error.value.code == 1
    assert not local.PRIVATE.exists()
    output = capsys.readouterr().out
    assert "private-marker" not in output
    assert all(label in output for label in ["./local build", "3000", "8000", ".secrets/local"])


@pytest.mark.parametrize("failure", ["permissions", "endpoint", "profile", "symlink"])
def test_doctor_invalid_secrets_do_not_contact_google(doctor_env, failure, capsys):
    installation, _, api = doctor_env
    key = local.PRIVATE / "google-adc.json"
    if failure == "permissions":
        key.chmod(0o644)
    if failure == "endpoint":
        key.write_text(json.dumps({"type": "service_account", "token_uri": "https://private-marker.test"}))
    if failure == "profile":
        (local.PRIVATE / "installation.json").write_text('{"private-marker":')
    if failure == "symlink":
        key.rename(local.PRIVATE / "other")
        key.symlink_to("other")
    assert not local.doctor(True)
    api.request.assert_not_called()
    output = capsys.readouterr().out
    assert "private-marker" not in output and installation.spreadsheet not in output


@pytest.mark.parametrize("issue", ["none", "wrong_book", "disabled", "wrong_id", "duplicate", "unavailable"])
def test_doctor_reads_only_once_and_redacts(doctor_env, issue, capsys):
    from hub.google import fingerprint, row_cells

    installation, credentials, api = doctor_env
    owner = str(installation.owner)
    rows = {
        "SystemSettings": [{"key": "environment", "value": json.dumps(
            "private-marker" if issue == "wrong_book" else str(installation.environment)
        )}],
        "SchemaVersions": [{"schema_version": 1, "checksum": fingerprint(SYSTEM_TABS)}],
        "Users": [{"id": owner, "username": installation.username, "display_name": "private-marker",
                   "active": issue != "disabled"}],
        "PasswordCredentials": [{"user_id": owner, "password_hash": "scrypt-v1$" + "a"*32 + "$" + "b"*64}],
    }
    if issue == "wrong_id":
        rows["Users"][0]["id"] = rows["PasswordCredentials"][0]["user_id"] = str(uuid4())
    if issue == "duplicate":
        rows["Users"].append(rows["Users"][0])
    if issue == "unavailable":
        api.request.side_effect = StorageUnavailable("private-marker")
    else:
        sheets = []
        for name, records in rows.items():
            columns = (SYSTEM_TABS | AUTH_TABS)[name]
            values = [row_cells(list(columns))] + [row_cells([r.get(k) for k in columns]) for r in records]
            sheets.append({"properties": {"title": name}, "data": [{"rowData": values}]})
        api.request.return_value = {"sheets": sheets}
    assert local.doctor(True) == (issue == "none")
    assert credentials.call_args.kwargs["scopes"] == ["https://www.googleapis.com/auth/spreadsheets.readonly"]
    assert api.request.call_count == 1 and api.request.call_args.args[0] == "GET"
    output = capsys.readouterr().out
    for marker in (installation.spreadsheet, str(installation.environment), owner, "private-marker", "scrypt-v1"):
        assert marker not in output


def test_impersonated_local_adc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    endpoint = ("https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/"
                "test-user@test-project.iam.gserviceaccount.com:generateAccessToken")
    source = dict(type="authorized_user", client_id="fake", client_secret="fake", refresh_token="fake")
    data = dict(type="impersonated_service_account", source_credentials=source,
                service_account_impersonation_url=endpoint, delegates=[])
    adc = tmp_path / "google-adc.json"
    for path in (adc, tmp_path / "google-oauth.json"):
        path.write_text(json.dumps(data))
        path.chmod(0o600)
    local.check_credentials(tmp_path)
    creds = local.readonly_credentials(adc)
    assert creds._target_scopes == ["https://www.googleapis.com/auth/spreadsheets.readonly"]
    import google.auth
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(adc))
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "test-project")
    runtime, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/spreadsheets"])
    assert runtime._target_scopes == ["https://www.googleapis.com/auth/spreadsheets"]
    for invalid in (source, data | {"delegates": ["unexpected"]},
                    data | {"service_account_impersonation_url": endpoint.replace("googleapis.com", "example.org")},
                    data | {"source_credentials": source | {"token_uri": "https://example.org"}}):
        adc.write_text(json.dumps(invalid))
        with pytest.raises(ValueError):
            local.check_credentials(tmp_path)
        with pytest.raises(ValueError):
            local.readonly_credentials(adc)


def test_local_api_port() -> None:
    assert local.api_port("8218") == 8218
    for invalid in ("3000", "0", "65536", "80", "8000/path", "user@host"):
        with pytest.raises(ValueError):
            local.api_port(invalid)
