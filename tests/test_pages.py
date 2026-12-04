import asyncio
import json

from roosta import app as appmod
from roosta import pages, paths


def make_page(root, name, html="<title>Reading list</title><h1>Hi</h1>"):
    page = root / name
    page.mkdir(parents=True)
    (page / "index.html").write_text(html)
    return page


def test_custom_pages_are_listed_and_served_inside_their_folder(tmp_path, monkeypatch):
    pages_dir = tmp_path / "pages"
    page = make_page(pages_dir, "reading-list")
    (page / "app.js").write_text("console.log(1)")
    (tmp_path / "secret.txt").write_text("nope")
    make_page(pages_dir, "Bad Name")
    monkeypatch.setattr(paths, "PAGES_DIR", pages_dir)

    assert pages.custom_pages() == [{"name": "reading-list", "title": "Reading list", "url": "/pages/reading-list/"}]
    ok = asyncio.run(appmod.custom_page("reading-list", ""))
    assert str(ok.path).endswith("reading-list/index.html")
    assert asyncio.run(appmod.custom_page("reading-list", "app.js")).media_type == "text/javascript"
    for bad in ("../../secret.txt", "../reading-list/index.html", "missing.js"):
        assert asyncio.run(appmod.custom_page("reading-list", bad)).status_code == 404
    assert asyncio.run(appmod.custom_page("..", "")).status_code == 404


def test_workspace_page_replaces_the_shipped_one(tmp_path):
    assert pages.page_file("pulse", tmp_path).name == "pulse.html"
    make_page(tmp_path, "pulse", "<title>My pulse</title>")
    assert pages.page_file("pulse", tmp_path) == tmp_path / "pulse" / "index.html"
    # It keeps the shipped nav link rather than adding a second one.
    assert pages.custom_pages(tmp_path) == []


def test_workspace_files_returns_frontmatter_without_bodies(tmp_path):
    readme = tmp_path / "projects" / "atlas" / "README.md"
    readme.parent.mkdir(parents=True)
    readme.write_text("---\ntitle: Atlas\nstatus: active\n---\n# Atlas\n\nSecret body.\n")
    (tmp_path / ".roosta").mkdir()
    (tmp_path / ".roosta" / "x.md").write_text("hidden")
    files = pages.workspace_files("**/*.md", tmp_path)
    assert [f["path"] for f in files] == ["projects/atlas/README.md"]
    assert files[0]["frontmatter"] == {"title": "Atlas", "status": "active"}
    assert "Secret body" not in json.dumps(files)
    for bad in ("", "/etc/*.md", "../*.md"):
        try:
            pages.workspace_files(bad, tmp_path)
        except ValueError:
            continue
        raise AssertionError(bad)


def test_page_data_serves_only_json_a_skill_wrote(tmp_path, monkeypatch):
    data = tmp_path / "people"
    data.mkdir()
    (data / "roster.json").write_text('{"people": []}')
    (data / "notes.txt").write_text("x")
    monkeypatch.setattr(pages, "PAGE_DATA_DIR", tmp_path)
    assert str(asyncio.run(appmod.api_page_data("people", "roster.json")).path).endswith("roster.json")
    assert asyncio.run(appmod.api_page_data("people", "notes.txt")).status_code == 404
    assert asyncio.run(appmod.api_page_data("people", "../people/roster.json")).status_code == 404


def test_catalogue_and_routes_refuse_redirected_page_folders(tmp_path, monkeypatch):
    root = tmp_path / "pages"
    make_page(root, "good")
    sibling = make_page(tmp_path, "sibling")
    (sibling / "data.json").write_text("{}")
    for name in ("linked", "pulse"):
        (root / name).symlink_to(sibling)
    monkeypatch.setattr(paths, "PAGES_DIR", root)
    monkeypatch.setattr(pages, "PAGE_DATA_DIR", root)
    assert [p["name"] for p in pages.custom_pages()] == ["good"]
    assert asyncio.run(appmod.custom_page("linked", "")).status_code == 404
    assert asyncio.run(appmod.api_page_data("linked", "data.json")).status_code == 404
    assert pages.page_file("pulse") == paths.STATIC_DIR / "pulse.html"


def test_workspace_file_dates_are_json_safe(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "WORKSPACE", tmp_path)
    (tmp_path / "note.md").write_text("---\nverified: [{at: 2026-12-01}]\n---\n# Notes\n")
    response = asyncio.run(appmod.api_workspace_files("*.md"))
    assert json.loads(response.body)[0]["frontmatter"]["verified"] == [{"at": "2026-12-01"}]


def test_discovery_skips_unreadable_entry_and_bounds_title_read(tmp_path, monkeypatch):
    from pathlib import Path
    make_page(tmp_path, "large", " " * 5000 + "<title>Too late</title>")
    broken = make_page(tmp_path, "broken")
    read_sizes = []
    read = Path.open
    def open_index(path, *args, **kwargs):
        if path.parent == broken:
            raise PermissionError
        stream = read(path, *args, **kwargs)
        original = stream.read
        def bounded(size=-1):
            read_sizes.append(size)
            assert 0 < size <= 4000
            return original(size)
        stream.read = bounded
        return stream
    monkeypatch.setattr(Path, "open", open_index)
    assert pages.custom_pages(tmp_path) == [{"name": "large", "title": "Large", "url": "/pages/large/"}]
    assert sum(read_sizes) == 4000


def test_template_assets_resolve_from_override_and_custom_urls(tmp_path, monkeypatch):
    from urllib.parse import urljoin
    from html.parser import HTMLParser
    import re
    skill = (paths.CORE_SKILLS_DIR / "page-builder/SKILL.md").read_text()
    html = re.search(r"```html\n(.*?)\n```", skill, re.S)[1].replace("/pages/reading-list/", "/pages/pulse/")
    class Assets(HTMLParser):
        def handle_starttag(self, tag, attrs):
            values = dict(attrs)
            if tag == "script" and values.get("type") == "module":
                self.module = values["src"]
    parser = Assets()
    parser.feed(html)
    folder = make_page(tmp_path, "pulse", html)
    (folder / "app.js").write_text("export {};")
    monkeypatch.setattr(paths, "PAGES_DIR", tmp_path)
    assert pages.page_file("pulse").read_text() == html
    assert html.index("tabler.min.css") < html.index("shell.css") < html.index("theme.js") < html.index("</head>")
    for location in ["/pages/pulse/", "/pulse"]:
        resolved = urljoin(location, parser.module)
        _, prefix, page, asset = resolved.split("/")
        assert prefix == "pages" and asyncio.run(appmod.custom_page(page, asset)).path == folder / "app.js"
