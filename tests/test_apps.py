import importlib
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from flowpilot.models import AutomationError


def app_module():
    assert importlib.util.find_spec("flowpilot.apps"), "Installed application catalog is missing"
    return importlib.import_module("flowpilot.apps")


def exe_app(tmp_path, name="Obsidian", filename="Obsidian.exe", **kwargs):
    module = app_module()
    target = tmp_path / filename
    target.write_bytes(b"installed executable fixture")
    return module.InstalledApp("exe:" + filename, name, "exe", str(target), **kwargs)


def catalog_for(*records):
    return app_module().AppCatalog(discover=lambda: records)


def test_catalog_discovers_lazily_and_caches_names(tmp_path):
    module = app_module()
    calls = []
    obsidian = exe_app(tmp_path)

    def discover():
        calls.append(True)
        return [obsidian]

    catalog = module.AppCatalog(discover=discover)
    assert calls == []
    assert [app.name for app in catalog.search("obsidian")] == ["Obsidian"]
    assert catalog.names() == ["Obsidian"]
    assert len(calls) == 1


def test_catalog_snapshot_is_immutable_cached_and_retains_duplicate_names():
    module = app_module()
    calls = []
    records = [
        module.InstalledApp(f"editor{i}", "Editor", "appsfolder", f"editor{i}")
        for i in range(module.MAX_MATCHES + 2)
    ]

    def discover():
        calls.append(True)
        return records

    catalog = module.AppCatalog(discover=discover)
    assert calls == []
    snapshot = catalog.snapshot()
    assert isinstance(snapshot, tuple)
    assert len(snapshot) == len(records)
    assert len({entry.id for entry in snapshot}) == len(records)
    assert catalog.snapshot() is snapshot
    assert len(calls) == 1
    with pytest.raises(FrozenInstanceError):
        snapshot[0].name = "Changed"
    records.clear()
    assert catalog.snapshot() is snapshot
    names = catalog.names()
    names.clear()
    assert len(catalog.snapshot()) == len(snapshot)
    assert len(catalog.search("Editor")) == module.MAX_MATCHES


def test_catalog_refresh_replaces_snapshot_and_invalidates_old_selected_identity():
    module = app_module()
    records = [module.InstalledApp("editor", "Editor", "appsfolder", "editor")]
    catalog = module.AppCatalog(discover=lambda: records)
    before = catalog.snapshot()
    records[:] = [replace(records[0], name="Editor 2")]
    assert catalog.snapshot() is before
    catalog.refresh()
    after = catalog.snapshot()
    assert after is not before
    assert before[0].name == "Editor"
    assert after[0].name == "Editor 2"
    assert catalog.names() == ["Editor 2"]
    with pytest.raises(AutomationError, match="changed after selection"):
        catalog.validate(before[0])


def test_exact_registered_names_and_discovered_binary_aliases_beat_search_matches(tmp_path):
    code = exe_app(tmp_path, "Microsoft Visual Studio Code", "Code.exe")
    studio = exe_app(tmp_path, "Microsoft Visual Studio 2022", "devenv.exe")
    catalog = catalog_for(studio, code)
    assert catalog.exact("VS Code") == []
    assert catalog.exact("vscode") == []
    assert catalog.exact("Code")[0].id == code.id  # Actual executable metadata, not an app-name table.
    assert [app.name for app in catalog.search("Microsoft Visual Studio Code")] == [
        "Microsoft Visual Studio Code"
    ]
    assert {app.name for app in catalog.search("visual studio")} == {
        "Microsoft Visual Studio Code",
        "Microsoft Visual Studio 2022",
    }


def test_store_and_win32_display_names_match_without_guessing_targets(tmp_path):
    module = app_module()
    apps = [
        module.InstalledApp(
            "store:calculator", "Calculator", "appsfolder", "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"
        ),
        exe_app(tmp_path, "Adobe Acrobat (64-bit)", "Acrobat.exe"),
        exe_app(tmp_path, "Café Editor", "Cafe.exe"),
    ]
    catalog = catalog_for(*apps)
    assert catalog.search("calculator")[0].target == "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"
    assert catalog.search("adobe acrobat")[0].name == "Adobe Acrobat (64-bit)"
    assert catalog.search("CAFÉ editor")[0].name == "Café Editor"
    assert catalog.search("acro")[0].name == "Adobe Acrobat (64-bit)"
    assert catalog.search("ac") == []


@pytest.mark.parametrize("qualifier", ["desktop", "application", "program", "desktop app"])
def test_generic_trailing_qualifiers_resolve_installed_display_names(tmp_path, qualifier):
    chatgpt = exe_app(tmp_path, "ChatGPT", "ChatGPT.exe")
    catalog = catalog_for(chatgpt)
    assert [app.id for app in catalog.search("ChatGPT " + qualifier)] == [chatgpt.id]
    assert catalog.search(qualifier) == []


def test_trailing_qualifiers_preserve_full_exact_and_token_matches(tmp_path):
    github = exe_app(tmp_path, "GitHub", "github.exe")
    desktop = exe_app(tmp_path, "GitHub Desktop", "github-desktop.exe")
    preview = exe_app(tmp_path, "ChatGPT Desktop Preview", "chatgpt-preview.exe")
    chatgpt = exe_app(tmp_path, "ChatGPT", "chatgpt.exe")
    catalog = catalog_for(github, desktop, preview, chatgpt)
    assert [app.id for app in catalog.search("GitHub Desktop")] == [desktop.id]
    assert [app.id for app in catalog.search("ChatGPT desktop")] == [preview.id]
    assert catalog.search("ChatGPT & calc application") == []


@pytest.mark.parametrize(
    "binary, name, alias, arguments",
    [
        ("explorer.exe", "File Explorer", "windows explorer", r"C:\\SDK\\Docs"),
        ("chrome.exe", "Google Chrome", "chrome", "--app-id=acme"),
        ("msedge.exe", "Microsoft Edge", "edge", "--app=https://example.test/docs"),
    ],
)
def test_shortcuts_using_host_executables_do_not_inherit_host_aliases(
    tmp_path, binary, name, alias, arguments
):
    module = app_module()
    host = exe_app(tmp_path, name, binary)
    link = tmp_path / "Windows Software Development Kit.lnk"
    link.write_bytes(b"existing alternate-target shortcut")
    hosted = module.InstalledApp(
        "shortcut:sdk",
        "Windows Software Development Kit",
        "shortcut",
        str(link),
        shortcut=module.ShortcutMetadata(host.target, arguments),
    )
    catalog = catalog_for(host, hosted)
    assert [app.id for app in catalog.exact(host.name)] == [host.id]
    selected = catalog.search("Windows Software Development Kit")[0]
    assert selected.id == hosted.id
    assert alias not in selected.aliases
    assert binary not in selected.process_names
    from flowpilot.native import window_matches_app

    assert not window_matches_app(selected, {"process": binary, "app_id": ""})


def test_alternate_host_executable_name_with_arguments_does_not_gain_binary_alias(tmp_path):
    hosted = exe_app(tmp_path, "Acme Docs", "chrome.exe", arguments=("--app=https://example.test",))
    catalog = catalog_for(hosted)
    assert catalog.search("chrome") == []
    assert catalog.search("google chrome") == []
    assert catalog.search("Acme Docs")[0].id == hosted.id


def test_notepad_alias_does_not_turn_notepad_plus_plus_into_notepad(tmp_path):
    notepad = exe_app(tmp_path, "Notepad", "notepad.exe")
    plus = exe_app(tmp_path, "Notepad++", "notepad++.exe")
    catalog = catalog_for(plus, notepad)
    assert [app.name for app in catalog.search("notepad")] == ["Notepad"]
    assert [app.name for app in catalog.search("notepad++")] == ["Notepad++"]


def test_duplicate_launches_merge_names_and_keep_one_selection(tmp_path):
    module = app_module()
    obsidian = exe_app(tmp_path)
    shortcut = tmp_path / "My Notes.lnk"
    shortcut.write_bytes(b"shortcut")
    link = module.InstalledApp(
        "link:notes",
        "My Notes",
        "shortcut",
        str(shortcut),
        shortcut=module.ShortcutMetadata(obsidian.target),
    )
    catalog = catalog_for(link, obsidian, replace(obsidian, id="duplicate:obsidian"))
    assert len(catalog.names()) == 1
    assert len(catalog.search("My Notes")) == 1
    assert catalog.search("My Notes")[0].target == obsidian.target


@pytest.mark.parametrize(
    "query",
    ["notepad & calc", "notepad; calc", "notepad | cmd", "notepad`", "notepad\n", "C:\\notepad.exe"],
)
def test_command_text_is_never_resolved_as_an_executable(tmp_path, query):
    catalog = catalog_for(exe_app(tmp_path, "Notepad", "notepad.exe"))
    assert catalog.search(query) == []


def test_missing_names_have_suggestions_and_search_is_bounded(tmp_path):
    module = app_module()
    records = [
        module.InstalledApp(f"app:{i}", f"Acme Editor {i}", "exe", str(tmp_path / f"editor{i}.exe"))
        for i in range(40)
    ]
    catalog = catalog_for(*records)
    assert 1 <= len(catalog.search("acme")) <= 20
    assert catalog.search("missing application") == []
    assert "Acme Editor 0" in catalog.names()
    with pytest.raises(AutomationError, match="no longer|not installed|not found"):
        catalog.get("missing-id")


def test_selected_app_and_aliases_are_immutable(tmp_path):
    app = exe_app(tmp_path, aliases=["notes"], process_names=["Obsidian.exe"])
    selected = catalog_for(app).search("notes")[0]
    assert selected.aliases == ("notes",)
    assert selected.process_names == ("obsidian.exe",)
    with pytest.raises(FrozenInstanceError):
        selected.target = "cmd.exe"


def test_search_articles_do_not_enable_typo_or_speech_guesses_for_execution(tmp_path):
    catalog = catalog_for(exe_app(tmp_path))
    selected = catalog.search("Obsidian")[0]
    assert catalog.search("the Obsidian desktop app") == [selected]
    assert catalog.search("obsedian") == []
    assert catalog.exact("the Obsidian desktop app") == []
    assert catalog.search("all my notes") == []


def test_actual_name_with_leading_the_wins_over_speech_article(tmp_path):
    first = exe_app(tmp_path, "The Editor", "TheEditor.exe")
    second = exe_app(tmp_path, "Editor", "Editor.exe")
    catalog = catalog_for(first, second)
    assert catalog.search("the editor")[0].name == "The Editor"


def test_apps_folder_validation_reads_only_selected_registration(tmp_path, monkeypatch):
    module = app_module()
    app = module.InstalledApp("registered", "My Editor", "appsfolder", "com.acme.editor")
    catalog = catalog_for(app)
    selected = catalog.search("My Editor")[0]
    catalog._discover = None
    queries = []

    def discover(shell=None, *, app_id=None):
        queries.append(app_id)
        return [app]

    monkeypatch.setattr(module, "_discover_apps_folder", discover)
    assert catalog.validate(selected) == selected
    assert queries == [app.target]


def test_selected_registration_uses_direct_shell_collection_lookup():
    module = app_module()
    calls = []
    item = SimpleNamespace(
        Name="Custom App",
        Path="com.acme.app",
        ExtendedProperty=lambda key: "com.acme.app" if key == "System.AppUserModel.ID" else "",
    )

    class Items:
        def Item(self, identity):
            calls.append(identity)
            return item

        def __iter__(self):
            pytest.fail("A selected registration must not enumerate every installed app")

    shell = SimpleNamespace(NameSpace=lambda key: SimpleNamespace(Items=lambda: Items()))
    result = module._discover_apps_folder(shell, app_id="com.acme.app")
    assert result[0].target == "com.acme.app"
    assert calls == ["com.acme.app"]


def test_folder_shortcut_cannot_claim_an_arbitrary_explorer_window(tmp_path):
    from flowpilot.native import window_matches_app

    module = app_module()
    explorer = exe_app(tmp_path, "File Explorer", "explorer.exe")
    link = tmp_path / "SDK docs.lnk"
    link.write_bytes(b"fixture")
    catalog = catalog_for(
        module.InstalledApp(
            "sdk",
            "SDK documentation",
            "shortcut",
            str(link),
            shortcut=module.ShortcutMetadata(explorer.target, '"D:\\SDK"'),
        )
    )
    app = catalog.search("SDK documentation")[0]
    assert not window_matches_app(app, {"process": "explorer.exe", "title": "Downloads"})


def test_refresh_reacquires_current_identity_and_rejects_removed_app(tmp_path):
    module = app_module()
    records = [exe_app(tmp_path)]
    catalog = module.AppCatalog(discover=lambda: records)
    selected = catalog.search("Obsidian")[0]
    assert catalog.get(selected.id) == selected
    records.clear()
    catalog.refresh()
    with pytest.raises(AutomationError, match="no longer|not installed|not found"):
        catalog.get(selected.id)


def test_revalidation_rejects_replaced_executable_and_fabricated_target(tmp_path):
    app = exe_app(tmp_path)
    catalog = catalog_for(app)
    selected = catalog.search("Obsidian")[0]
    assert selected.signature
    assert catalog.validate(selected) == selected
    with pytest.raises(AutomationError, match="changed|catalog"):
        catalog.validate(replace(selected, target=str(tmp_path / "cmd.exe")))
    Path(selected.target).write_bytes(b"changed installed binary")
    with pytest.raises(AutomationError, match="changed"):
        catalog.validate(selected)


def test_changed_launch_identity_invalidates_cache_before_fresh_selection(tmp_path):
    from flowpilot.models import StaleBinding

    app = exe_app(tmp_path, "Owned Editor", "OwnedEditor.exe")
    catalog = catalog_for(app)
    selected = catalog.exact("Owned Editor")[0]
    Path(selected.target).write_bytes(b"Updated installed binary")
    with pytest.raises(StaleBinding):
        catalog.validate(selected)
    fresh = catalog.exact("Owned Editor")[0]
    assert fresh.id == selected.id and fresh.signature != selected.signature
    assert catalog.validate(fresh) == fresh


def test_registered_identity_change_refreshes_before_selection_without_false_uninstall(tmp_path):
    from flowpilot.models import StaleBinding

    module = app_module()
    target = tmp_path / "OwnedEditor.exe"
    target.write_bytes(b"Owned executable")
    records = [module.InstalledApp("registered", "Owned Editor", "appsfolder", "com.owned.editor")]
    catalog = module.AppCatalog(discover=lambda: records)
    selected = catalog.exact("Owned Editor")[0]
    records[0] = replace(records[0], executable=str(target))
    with pytest.raises(StaleBinding):
        catalog.validate(selected)
    fresh = catalog.exact("Owned Editor")[0]
    assert fresh.id == selected.id and fresh.executable == str(target)
    assert catalog.validate(fresh) == fresh


def test_executable_launch_uses_only_bound_absolute_arguments(tmp_path, monkeypatch):
    module = app_module()
    catalog = catalog_for(exe_app(tmp_path))
    selected = catalog.search("Obsidian")[0]
    dispatched = []
    monkeypatch.setattr(module.subprocess, "Popen", lambda args, **kw: dispatched.append((args, kw)))
    assert catalog.launch(selected) == selected
    assert dispatched == [([selected.target], {"shell": False, "stdout": module.subprocess.DEVNULL, "stderr": module.subprocess.DEVNULL})]
    with pytest.raises(AutomationError):
        catalog.launch(replace(selected, target="notepad & calc"))
    assert len(dispatched) == 1


@pytest.mark.parametrize("target", ["notepad.exe", "https://example.test/app.exe", "custom-app:"])
def test_launch_rejects_relative_paths_urls_and_guessed_protocols(tmp_path, target, monkeypatch):
    module = app_module()
    app = module.InstalledApp("unsafe", "Some Application", "exe", target)
    dispatched = []
    monkeypatch.setattr(module.subprocess, "Popen", lambda *a, **kw: dispatched.append(a))
    with pytest.raises(AutomationError):
        catalog_for(app).launch(catalog_for(app).get(app.id))
    assert dispatched == []


def test_shortcut_launch_rechecks_metadata_and_link_contents(tmp_path, monkeypatch):
    module = app_module()
    exe = exe_app(tmp_path)
    link = tmp_path / "Obsidian.lnk"
    link.write_bytes(b"original link")
    metadata = module.ShortcutMetadata(exe.target, "--profile Default", str(tmp_path))
    monkeypatch.setattr(module, "_read_shortcut", lambda path: metadata)
    catalog = catalog_for(
        module.InstalledApp("link:obsidian", "Obsidian", "shortcut", str(link), shortcut=metadata)
    )
    selected = catalog.search("obsidian")[0]
    dispatched = []
    monkeypatch.setattr(module.os, "startfile", lambda target: dispatched.append(target), raising=False)
    assert catalog.launch(selected) == selected
    assert dispatched == [str(link)]
    old_stat = link.stat()
    link.write_bytes(b"replaced link")
    module.os.utime(link, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
    with pytest.raises(AutomationError, match="changed"):
        catalog.launch(selected)
    assert dispatched == [str(link)]


def test_store_launch_uses_current_catalog_id_and_rejects_uninstalled_app(monkeypatch):
    module = app_module()
    app_id = "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"
    records = [module.InstalledApp("store:calc", "Calculator", "appsfolder", app_id)]
    catalog = module.AppCatalog(discover=lambda: records)
    selected = catalog.search("calculator")[0]
    assert selected.process_names == ()  # No fabricated package-to-process map.
    assert "calculator" in selected.title_tokens
    dispatched = []
    monkeypatch.setattr(module.os, "startfile", lambda target: dispatched.append(target), raising=False)
    assert catalog.launch(selected) == selected
    assert dispatched == ["shell:AppsFolder\\" + app_id]
    records.clear()
    with pytest.raises(AutomationError, match="no longer|not installed|changed"):
        catalog.launch(selected)
    assert len(dispatched) == 1


def test_project_launch_cannot_inject_app_specific_flags(tmp_path, monkeypatch):
    module = app_module()
    code = exe_app(tmp_path, "Visual Studio Code", "Code.exe")
    project = tmp_path / "workspace with spaces"
    project.mkdir()
    catalog = catalog_for(code)
    selected = catalog.exact("Visual Studio Code")[0]
    dispatched = []
    monkeypatch.setattr(module.subprocess, "Popen", lambda args, **kw: dispatched.append((args, kw)))
    with pytest.raises(AutomationError, match="Project-specific"):
        catalog.launch(selected, project=project)
    assert dispatched == []
    with pytest.raises(AutomationError, match="Project-specific"):
        catalog.launch(selected, project="--command injected")
    obsidian = catalog_for(exe_app(tmp_path))
    with pytest.raises(AutomationError, match="Project-specific"):
        obsidian.launch(obsidian.search("obsidian")[0], project=project)
    assert dispatched == []


def test_project_launch_rejects_appsfolder_specific_recipes(tmp_path, monkeypatch):
    module = app_module()
    exe = exe_app(tmp_path, "Visual Studio Code", "Code.exe")
    app = module.InstalledApp(
        "appsfolder:code",
        "Visual Studio Code",
        "appsfolder",
        "Microsoft.VisualStudioCode",
        executable=exe.target,
    )
    project = tmp_path / "project"
    project.mkdir()
    catalog = catalog_for(app)
    selected = catalog.exact("Visual Studio Code")[0]
    dispatched = []
    monkeypatch.setattr(module.subprocess, "Popen", lambda args, **kw: dispatched.append((args, kw)))
    with pytest.raises(AutomationError, match="Project-specific"):
        catalog.launch(selected, project=project)
    assert dispatched == []


def test_distinct_registered_apps_using_one_browser_binary_are_preserved(tmp_path):
    module = app_module()
    chrome = exe_app(tmp_path, "Google Chrome", "chrome.exe")
    browser = module.InstalledApp(
        "appsfolder:chrome", "Google Chrome", "appsfolder", "Chrome", executable=chrome.target
    )
    web_app = module.InstalledApp(
        "appsfolder:acme", "Acme Board", "appsfolder", "Chrome._crx.acme", executable=chrome.target
    )
    catalog = catalog_for(browser, web_app)
    assert catalog.names() == ["Acme Board", "Google Chrome"]
    assert catalog.search("Acme Board")[0].target == "Chrome._crx.acme"


def test_shortcuts_with_distinct_browser_arguments_deduplicate_by_registered_id(tmp_path):
    module = app_module()
    chrome = exe_app(tmp_path, "Google Chrome", "chrome.exe")
    web_app = module.InstalledApp(
        "appsfolder:acme", "Acme Board", "appsfolder", "Chrome._crx.acme", executable=chrome.target
    )
    link = tmp_path / "Acme Board.lnk"
    link.write_bytes(b"existing web application shortcut")
    shortcut = module.InstalledApp(
        "shortcut:acme",
        "Acme Board",
        "shortcut",
        str(link),
        shortcut=module.ShortcutMetadata(chrome.target, "--app-id=acme", app_id="Chrome._crx.acme"),
    )
    catalog = catalog_for(web_app, shortcut)
    assert len(catalog.names()) == 1
    assert catalog.search("Acme Board")[0].target == "Chrome._crx.acme"
    assert catalog.search("chrome") == []


def test_appsfolder_discovery_keeps_display_id_and_physical_process_metadata(tmp_path):
    module = app_module()
    executable = exe_app(tmp_path, "Acme Editor", "Acme Editor.exe")
    props = {"System.AppUserModel.ID": "com.acme.editor", "System.Link.TargetParsingPath": executable.target}
    item = SimpleNamespace(
        Name="Acme Editor", Path="com.acme.editor", ExtendedProperty=lambda key: props.get(key, "")
    )
    shell = SimpleNamespace(NameSpace=lambda key: SimpleNamespace(Items=lambda: [item]))
    catalog = catalog_for(*module._discover_apps_folder(shell), executable)
    selected = catalog.search("Acme Editor")[0]
    assert len(catalog.names()) == 1
    assert selected.kind == "appsfolder"
    assert selected.target == "com.acme.editor"
    assert selected.process_names == ("acme editor.exe",)


def test_reading_start_menu_shortcuts_preserves_existing_arguments_without_saving(tmp_path):
    module = app_module()
    exe = exe_app(tmp_path)
    link = tmp_path / "Obsidian.lnk"
    link.write_bytes(b"existing shortcut fixture")

    def forbidden_save():
        pytest.fail("Read-only discovery must not save shortcuts")

    shell = SimpleNamespace(
        CreateShortcut=lambda path: SimpleNamespace(
            TargetPath=exe.target,
            Arguments='--profile "Personal Notes"',
            WorkingDirectory=str(tmp_path),
            Save=forbidden_save,
        )
    )
    records = module._discover_shortcuts(shell, [tmp_path])
    selected = catalog_for(*records).search("obsidian")[0]
    assert selected.shortcut.target == exe.target
    assert selected.shortcut.arguments == '--profile "Personal Notes"'
    assert selected.shortcut.working_directory == str(tmp_path)


def test_default_catalog_is_lazy_and_module_does_not_import_windows_dependencies(monkeypatch):
    module = app_module()

    def fail_if_discovered():
        pytest.fail("Creating a catalog must not initialize Windows COM")

    monkeypatch.setattr(module, "discover_installed_apps", fail_if_discovered)
    module.AppCatalog()


def test_joined_spoken_name_still_resolves_the_discovered_app(tmp_path):
    catalog = catalog_for(exe_app(tmp_path, name="Grok Bot"))

    assert [app.name for app in catalog.exact("GrokBot")] == ["Grok Bot"]
    assert [app.name for app in catalog.search("grokbot")] == ["Grok Bot"]
    # A genuinely different name is never guessed.
    assert catalog.exact("GraphBot") == []
