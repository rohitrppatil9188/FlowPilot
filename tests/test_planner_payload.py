"""The planner payload stays bounded and goal-relevant."""

import importlib


def component():
    return importlib.import_module("flowpilot.command_planner")


def installed(name, aliases=()):
    from flowpilot.apps import InstalledApp

    return InstalledApp("id:" + name, name, "exe", "C:/fixture/" + name.replace(" ", "_") + ".exe",
                        aliases=aliases)


def test_goal_named_apps_rank_ahead_and_bound_the_list():
    entries = [installed("Antigravity"), installed("Zebra Notes")] + [
        installed(f"Filler {index}") for index in range(90)]
    chosen = component().relevant_apps(tuple(entries), "go to Antigravity and change the model to Opus 4.6")
    names = [app.name for app in chosen]
    assert names[0] == "Antigravity"
    assert "Zebra Notes" not in names
    assert len(names) <= 60


def test_matching_prefers_more_goal_tokens():
    entries = [installed("Antigravity"), installed("Antigravity Help Center")]
    chosen = component().relevant_apps(tuple(entries), "open Antigravity Help Center")
    assert [app.name for app in chosen] == ["Antigravity Help Center", "Antigravity"]


def test_aliases_and_prefixes_contribute_to_relevance():
    entries = [installed("File Explorer"), installed("Zebra Notes")]
    chosen = component().relevant_apps(tuple(entries), "open the file manager")
    assert [app.name for app in chosen] == ["File Explorer"]


def test_goal_without_app_names_gets_a_bounded_alphabetical_slice():
    entries = [installed(f"App {index:02d}") for index in range(100)]
    chosen = component().relevant_apps(tuple(entries), "type my notes into the current window")
    assert len(chosen) == 60
    assert [app.name for app in chosen] == sorted(app.name for app in entries)[:60]


def test_canonical_spoken_name_resolves_to_discovered_catalog_entry():
    from flowpilot.apps import AppCatalog

    catalog = AppCatalog(lambda: [installed("File Explorer")])
    matches = catalog.exact("File Manager")
    assert [app.name for app in matches] == ["File Explorer"]
