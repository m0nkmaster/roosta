"""Command targets use disposable workspaces and fake turns, never connected services."""
import asyncio
import json
import os
import re
import subprocess
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from roosta import app as appmod, commands, skills
from roosta.chat import TurnHandle
from roosta.scheduler import TaskRunner
from roosta.task_config import TaskConfig, TaskState


def skill(root, name, description='A useful job'):
    file = root / name / 'SKILL.md'
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(f'---\nname: {name}\ndescription: {description}\n---\n\n# Instructions\n')
    return file


@pytest.fixture
def catalogue(tmp_path, monkeypatch):
    workspace, home, core = (tmp_path / name for name in ('workspace', 'home', 'core'))
    for path in (workspace, home, core):
        path.mkdir()
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: home))
    from roosta import paths
    monkeypatch.setattr(paths, 'WORKSPACE', workspace)
    monkeypatch.setattr(paths, 'CORE_SKILLS_DIR', core)
    return workspace, home, core


def test_catalogue_explicit_sources_and_normal_precedence(catalogue):
    workspace, home, core = catalogue
    local = skill(workspace / '.agents/skills', 'research')
    user = skill(home / '.agents/skills', 'research')
    skill(home / '.cursor/skills', 'user-only')
    (workspace / '.claude').symlink_to(workspace / '.agents', target_is_directory=True)
    rows = skills.invocation_catalogue(workspace, core)
    research = [s for s in rows if s['name'] == 'research']
    assert len(research) == 2
    assert {s['source'] for s in research} == {'workspace .agents', 'user .agents'}
    assert len({s['id'] for s in research}) == 2
    assert next(s for s in research if s['preferred'])['path'] == str(local)
    assert skills.find_skill_files('research', workspace, workspace, core)[0] == local
    selected = commands.invocation({'skill_id': next(s['id'] for s in research if s['path'] == str(user))}, workspace, core)
    assert str(user) in selected['voice']
    assert 'PAUSE/sender' in selected['voice'] and 'Do not create a schedule' in selected['voice']
    assert skills.find_skill_files('research', workspace, workspace, core)[0] == local
    assert any(s['name'] == 'user-only' for s in rows)
    assert not (workspace / '.office/tasks.yaml').exists()


def test_core_and_fork_owners_stay_canonical(catalogue):
    workspace, home, core = catalogue
    installed = skill(core, 'setup')
    skill(home / '.agents/skills', 'setup')
    skill(workspace / '.agents/skills', 'setup')
    skill(core, 'actor')
    skill(core, 'sender')
    rows = skills.invocation_catalogue(workspace, core)
    assert len(rows) == 1 and rows[0]['path'] == str(installed)
    fork = skill(workspace / skills.FORKS, 'setup')
    rows = skills.invocation_catalogue(workspace, core)
    assert len(rows) == 1 and rows[0]['path'] == str(fork)
    assert rows[0]['source'] == 'workspace fork'


def test_bad_skills_and_disappearing_selection_are_not_invoked(catalogue):
    workspace, home, core = catalogue
    outside = skill(home, 'outside')
    linked = workspace / '.agents/skills/escaped'
    linked.parent.mkdir(parents=True)
    linked.symlink_to(outside.parent, target_is_directory=True)
    bad = skill(workspace / '.agents/skills', 'bad')
    bad.write_bytes(b'\xff')
    assert skills.invocation_catalogue(workspace, core) == []
    good = skill(core, 'good')
    choice = skills.invocation_catalogue(workspace, core)[0]
    good.unlink()
    for raw in ({'skill_id': choice['id']}, {'path': str(outside)}, None,
                {'skill_id': 'unknown'}, {'project': '../../private/a.md'}):
        with pytest.raises(ValueError):
            commands.invocation(raw, workspace, core)


@pytest.mark.parametrize("scope", ["workspace", "fork", "user"])
def test_discovery_root_cannot_redirect_outside_its_owner(catalogue, scope):
    workspace, home, core = catalogue
    root = {"workspace": workspace / ".cursor/skills", "fork": workspace / skills.FORKS,
            "user": home / ".cursor/skills"}[scope]
    outside = home / "other"
    skill(outside, "unlisted")
    root.parent.mkdir(parents=True)
    root.symlink_to(outside, target_is_directory=True)
    assert skills.invocation_catalogue(workspace, core) == []


def test_selected_source_reaches_actual_actor_prompt(catalogue, monkeypatch, fake_chat_connection):
    from test_chat_context import router_at, capture_turns, use_sessions
    workspace, home, core = catalogue
    skill(workspace / '.agents/skills', 'research')
    user = skill(home / '.agents/skills', 'research')
    selected = next(row for row in skills.invocation_catalogue(workspace, core) if row['source'] == 'user .agents')
    item = {'id': 'chat:0123456789ab', 'title': 'Research',
            **commands.invocation({'skill_id': selected['id']}, workspace, core)}
    router = router_at(workspace)
    async def create():
        return str(uuid.uuid4())
    use_sessions(monkeypatch, create)
    calls = capture_turns(monkeypatch)
    async def run():
        return [event async for event in router.run_turn(item['id'], item, 'Research the pilot')]
    asyncio.run(run())
    assert len(calls) == 1
    prompt = calls[0][1]
    assert f'research: {user}\n' in prompt
    assert 'Explicit one-off skill route for this turn only' in prompt
    assert 'PAUSE/sender' in prompt
    assert 'Research the pilot' in prompt
    sid = router._sessions.get(item['id'])
    async def followup():
        ordinary = {'id': item['id'], 'title': 'Research'}
        return [event async for event in router.run_turn(item['id'], ordinary, 'Discuss the result')]
    asyncio.run(followup())
    assert router._sessions.get(item['id']) == sid
    assert len(calls) == 2
    assert 'Explicit one-off skill route for this turn only' not in calls[-1][1]


def test_project_refresh_scope_and_authored_bytes(catalogue):
    workspace, home, core = catalogue
    readme = workspace / 'projects/pilot/README.md'
    readme.parent.mkdir(parents=True)
    original = b'---\ntitle: Pilot launch\n---\n# Pilot\n\nAuthored notes.\n'
    readme.write_bytes(original)
    skill(core, 'project-refresh')
    targets = commands.targets(workspace, core)
    assert targets['projects'][0]['name'] == 'Pilot launch'
    result = commands.invocation({'project': 'projects/pilot/README.md'}, workspace, core)
    assert result['invoked_skill']['name'] == 'project-refresh'
    assert f"only to {readme.parent / 'refresh.md'}." in result['voice']
    assert 'Do not edit authored notes or the README' in result['voice']
    assert result['context_documents'][0]['path'] == 'projects/pilot/README.md'
    assert readme.read_bytes() == original
    assert not (readme.parent / 'refresh.md').exists()  # preview never runs AI or writes content
    with pytest.raises(ValueError):
        commands.invocation({'project': 'projects/pilot/README.md', 'skill_id': 'x'}, workspace, core)


@pytest.mark.parametrize("kind", ["symlink", "dangling", "hardlink", "directory", "readonly", "loop"])
def test_project_refresh_refuses_unsafe_output(catalogue, kind):
    workspace, home, core = catalogue
    skill(core, "project-refresh")
    readme = workspace / "projects/pilot/README.md"
    readme.parent.mkdir(parents=True)
    readme.write_text("# Pilot")
    output = readme.with_name("refresh.md")
    if kind == "hardlink":
        os.link(readme, output)
    elif kind == "directory":
        output.mkdir()
    elif kind == "readonly":
        output.touch()
        output.chmod(0o444)
    else:
        output.symlink_to({"symlink": readme, "dangling": home / "missing", "loop": output}[kind])
    with pytest.raises(ValueError, match="destination"):
        commands.invocation({"project": "projects/pilot/README.md"}, workspace, core)
    assert readme.read_text() == "# Pilot"


def test_project_and_requested_documents_share_limits(catalogue):
    from roosta.workspace import MAX_CONTEXT_BYTES, MAX_CONTEXT_FILES
    workspace, _, core = catalogue
    skill(core, "project-refresh")
    project = "projects/pilot/README.md"
    readme = workspace / project
    readme.parent.mkdir(parents=True)
    readme.write_text("# Pilot")
    paths = [f"note-{i}.md" for i in range(MAX_CONTEXT_FILES)]
    for path in paths:
        (workspace / path).write_text("Note")
    def invoke(attachments):
        return commands.invocation({"project": project}, workspace, core, attachments)["context_documents"]
    with pytest.raises(ValueError, match="up to 8"):
        invoke(paths)
    accepted = [*paths[:-1], project]
    assert [doc["path"] for doc in invoke(accepted)] == accepted
    (workspace / paths[0]).write_bytes(b"x" * MAX_CONTEXT_BYTES)
    with pytest.raises(ValueError, match="192 KB"):
        invoke(paths[:1])


def test_trigger_coalesces_running_and_queued_work():
    runner = TaskRunner()
    runner._triggers = {'worker': asyncio.Event()}
    runner._states = {'worker': TaskState(id='worker', skill='test', interval=1800, status='idle')}
    assert runner.trigger('unknown') is False
    assert runner.trigger('worker') and runner.trigger('worker')
    assert runner._triggers['worker'].is_set()
    runner._triggers['worker'].clear()
    runner._states['worker'].status = 'running'
    assert runner.trigger('worker') and runner.trigger('worker')
    assert not runner._triggers['worker'].is_set()


def test_invocation_api_validation_duplicate_activation_and_origin(catalogue, monkeypatch):
    workspace, home, core = catalogue
    skill(core, 'research')
    choice = skills.invocation_catalogue(workspace, core)[0]
    calls, active = [], set()
    existing = 'chat:2123456789ab'
    class Router:
        sessions = SimpleNamespace(has_item=lambda item: item in active or item == existing)
        known_item = lambda self, item: {'id': existing} if item == existing else None
        active_items = lambda self: list(active)
        active_invocation_documents = set()
        invocation_conflict = appmod.ChatRouter.invocation_conflict
        def start_turn(self, item_id, item, message, *, origin):
            calls.append((item_id, item, message))
            active.add(item_id)
            queue = asyncio.Queue()
            if item.get('invoked_skill'):
                queue.put_nowait({'kind': 'invocation_accepted'})
            queue.put_nowait({'kind': '_close'})
            return TurnHandle(events=queue)
    monkeypatch.setattr(appmod, 'chat_router', Router())
    monkeypatch.setattr(appmod, 'setup_item', lambda board: None)
    async def scenario():
        async with AsyncClient(transport=ASGITransport(app=appmod.app), base_url='http://localhost') as client:
            body = {'item_id': 'chat:0123456789ab', 'message': 'Research this task', 'invocation': {'skill_id': choice['id']}}
            # Browser-origin guard applies to explicit invocations as to approved sends.
            assert (await client.post('/api/board/chat', json=body, headers={'Origin': 'https://other.invalid'})).status_code == 403
            assert not calls
            for invalid in [None, '', ['attempt'], 'bad!', 'a' * 81]:
                response = await client.post('/api/board/chat', json={**body, 'attempt_id': invalid})
                assert response.status_code == 400
            response = await client.post('/api/board/chat', json={**body, 'message': ''})
            assert response.status_code == 400
            response = await client.post('/api/board/chat', json={**body, 'invocation': {'skill_id': 'missing'}})
            assert response.status_code == 400
            responses = await asyncio.gather(*(client.post('/api/board/chat', json=body) for _ in range(2)))
            assert sorted(r.status_code for r in responses) == [200, 409]
            assert len(calls) == 1
            item = calls[0][1]
            assert item['attempt_id']
            assert item['id'] == body['item_id']
            assert item['invoked_skill']['path'] == choice['path']
            assert 'External writes must pause for approval' in item['voice']
            assert not (workspace / '.office/tasks.yaml').exists()
            # Inline skills are a one-turn route in an existing chat, not a new conversation.
            existing_body = {**body, 'item_id': existing, 'message': 'Use our earlier context'}
            responses = await asyncio.gather(*(client.post('/api/board/chat', json=existing_body) for _ in range(2)))
            assert sorted(r.status_code for r in responses) == [200, 409]
            assert len(calls) == 2 and calls[-1][0] == existing
            assert calls[-1][1]['invoked_skill']['id'] == choice['id']
            assert calls[-1][2] == 'Use our earlier context'
            active.remove(existing)
            response = await client.post('/api/board/chat', json={**existing_body, 'invocation': {'project': 'projects/pilot/README.md'}})
            assert response.status_code == 409  # project command still requires a fresh chat
            skill(core, 'project-refresh')
            readme = workspace / 'projects/pilot/README.md'
            readme.parent.mkdir(parents=True)
            readme.write_text('# Pilot')
            (workspace / 'note.md').write_text('Evidence')
            refresh = {**body, 'item_id': 'chat:4123456789ab', 'invocation': {'project': 'projects/pilot/README.md'},
                       'context_paths': ['note.md', 'projects/pilot/README.md']}
            output = readme.with_name('refresh.md')
            output.symlink_to(readme)
            count = len(calls)
            assert (await client.post('/api/board/chat', json=refresh)).status_code == 400
            assert len(calls) == count
            output.unlink()
            output.write_text('# Derived project refresh')
            assert (await client.post('/api/board/chat', json=refresh)).status_code == 200
            assert [doc['path'] for doc in calls[-1][1]['context_documents']] == refresh['context_paths']
            hire = 'hire:3123456789ab'
            response = await client.post('/api/board/chat', json={**body, 'item_id': hire})
            assert response.status_code == 200
            assert calls[-1][1]['voice'].startswith(appmod.hire_chat_item(hire)['voice'] + '\n\n')
            assert 'External writes must pause for approval' in calls[-1][1]['voice']
            document = {**body, 'item_id': 'doc:./note.md'}
            assert (await client.post('/api/board/chat', json=document)).status_code == 200
            assert calls[-1][0] == 'doc:note.md'
            count = len(calls)
            assert (await client.post('/api/board/chat', json=document)).status_code == 409
            assert len(calls) == count
            # No slash parsing in the endpoint: literal slash messages are ordinary chat.
            response = await client.post('/api/board/chat', json={'item_id': 'chat:1123456789ab', 'message': '/run literal text'})
            assert response.status_code == 200 and calls[-1][2] == '/run literal text'
            assert 'invoked_skill' not in calls[-1][1]
    asyncio.run(scenario())


@pytest.mark.parametrize("project", [False, True])
def test_recorded_draft_retry(catalogue, monkeypatch, fake_chat_connection, project):
    from test_chat_context import capture_turns, router_at, use_sessions
    workspace, _, core = catalogue
    skill(core, 'project-refresh')
    readme = workspace / 'projects/pilot/README.md'
    readme.parent.mkdir(parents=True)
    readme.write_text('# Pilot')
    selection = {'project': 'projects/pilot/README.md'} if project else {
        'skill_id': skills.invocation_catalogue(workspace, core)[0]['id']}
    router = router_at(workspace)
    monkeypatch.setattr(appmod, 'chat_router', router)
    monkeypatch.setattr(appmod, 'setup_item', lambda board: None)
    async def create():
        return str(uuid.uuid4())
    use_sessions(monkeypatch, create)
    calls = capture_turns(monkeypatch)
    item = 'chat:0123456789ab'
    body = {'item_id': item, 'invocation': selection, 'message': 'Original task', 'draft_token': 'first-draft'}

    uploads = workspace / 'uploads'
    monkeypatch.setattr(appmod, 'UPLOADS_DIR', uploads)
    attachment = appmod.attachments.save(uploads, item, 'notes.txt', b'Original evidence')
    body['uploads'] = [attachment['id']]

    async def scenario():
        async with AsyncClient(transport=ASGITransport(app=appmod.app), base_url='http://localhost') as client:
            async def post(**changes):
                return await client.post('/api/board/chat', json={**body, **changes})

            if project:
                with monkeypatch.context() as patch:
                    def disk_full(*args, **kwargs):
                        raise OSError('disk full')
                    patch.setattr(router._persistent_history, 'append', disk_full)
                    assert (await post()).status_code == 503
                assert router.sessions.binding(item) and not router.sessions.get(item)
                assert not router.conversation_history(item) and not calls
            # Two destination tabs consumed copies of the same confirmed handoff.
            attempts = ('first-tab', 'second-tab')
            responses = await asyncio.gather(*(post(attempt_id=attempt) for attempt in attempts))
            statuses = sorted(response.status_code for response in responses)
            accepted = next(response for response in responses if response.status_code == 200)
            progress = json.loads(accepted.text.splitlines()[0].removeprefix('data: '))
            assert progress['kind'] == 'progress' and progress['item_id'] == item and progress['run_id']
            assert progress['attempt_id'] == attempts[responses.index(accepted)]
            assert statuses in ([200, 409], [200, 204])  # Still active or already recorded.
            # The browser loses the response. A new router sees only durable state.
            restored = router_at(workspace)
            monkeypatch.setattr(appmod, 'chat_router', restored)
            appmod.attachments.remove(uploads, item)
            assert (await post()).status_code == 204
            assert (await post(message='Edited task')).status_code == 409
            assert len(calls) == 1
            assert len([row for row in restored.conversation_history(item) if row['role'] == 'user']) == 1
            missing = await post(draft_token='second-draft')
            if not project:
                assert missing.status_code == 400 and 'Add it again' in missing.json()['error']
            response = await post(draft_token='second-draft', uploads=[])
            assert response.status_code == (409 if project else 200)
            assert len(calls) == (1 if project else 2)
            if project:
                restored._persistent_history.clear(item)
                # A real provider session still marks the conversation as used.
                assert restored.sessions.get(item)
                assert (await post()).status_code == 409
    asyncio.run(scenario())


@pytest.mark.parametrize("cancel_silent_run", [False, True])
def test_worker_receipt_survives_removal(catalogue, monkeypatch, fake_chat_connection, cancel_silent_run):
    from starlette.requests import Request
    from roosta import ai_backend
    from test_chat_context import capture_turns, router_at
    workspace, _, core = catalogue
    skill(core, 'research')
    tasks = {'scout': TaskConfig(id='scout', skill='research', dir=str(workspace))}
    monkeypatch.setattr(appmod, 'load_tasks_map', lambda: tasks)
    monkeypatch.setattr(appmod.runner, 'remove', tasks.pop)
    monkeypatch.setattr(appmod, 'chat_router', router_at(workspace))
    monkeypatch.setattr(appmod, 'setup_item', lambda board: None)
    monkeypatch.setattr(appmod, 'UPLOADS_DIR', workspace / 'uploads')
    calls = capture_turns(monkeypatch)
    item = 'worker:scout'
    body = {'item_id': item, 'invocation': {'skill_id': skills.invocation_catalogue(workspace, core)[0]['id']},
            'message': 'Review the note', 'draft_token': 'original'}

    async def scenario():
        async with AsyncClient(transport=ASGITransport(app=appmod.app), base_url='http://localhost') as client:
            url = '/api/board/chat'
            if cancel_silent_run:
                async def silent(run, prompt):
                    run.prompt_dispatched = True
                    calls.append(prompt)
                    await asyncio.Event().wait()
                    yield

                monkeypatch.setattr(ai_backend, 'stream', silent)
                request = Request({'type': 'http', 'scheme': 'http', 'server': ('localhost', 80),
                                   'client': ('127.0.0.1', 1234), 'path': url, 'headers': [], 'query_string': b''})
                response = await asyncio.wait_for(appmod.api_board_chat(body, request), 2)
                assert response.status_code == 200
                progress = json.loads((await asyncio.wait_for(anext(response.body_iterator), 2)).removeprefix('data: '))
                assert progress['kind'] == 'progress'
                assert progress['run_id'] == appmod.chat_router.active_progress[item]['run_id']
            else:
                assert (await client.post(url, json=body)).status_code == 200
            assert (await client.delete('/api/tasks/scout')).status_code == 200
            assert not appmod.chat_router.conversation_history(item)
            if cancel_silent_run:
                cancel = await client.post(f"/api/board/chat/{progress['run_id']}/cancel", json={'item_id': item})
                assert cancel.json() == {'cancelled': True}
                terminal = json.loads((await asyncio.wait_for(anext(response.body_iterator), 2)).removeprefix('data: '))
                assert terminal['payload']['interrupted']
                assert terminal['invocation_failure'] == {'error': terminal['payload']['reason']}
            router = router_at(workspace)
            monkeypatch.setattr(appmod, 'chat_router', router)
            assert all(row['role'] != 'user' for row in router.conversation_history(item))
            assert body['message'] not in (workspace / 'history.json').read_text()
            assert (await client.post(url, json=body, headers={'Origin': 'https://other.invalid'})).status_code == 403
            replay = await client.post(url, json=body)
            if cancel_silent_run:
                assert replay.status_code == 503 and replay.json() == terminal['invocation_failure']
                assert replay.headers['Roosta-Invocation-Receipt'] == body['draft_token']
                receipt = router.conversation_history(item, include_receipts=True)[0]
                assert 'invocation_pending' not in receipt
            else:
                assert replay.status_code == 204
                assert item not in router.conversation_histories()
            for change in ({'message': 'changed'}, {'invocation': {}}, {'uploads': []}, {'context_paths': []}):
                assert (await client.post(url, json={**body, **change})).status_code == 409
            assert (await client.post(url, json={**body, 'draft_token': 'new'})).status_code == 404
            assert (await client.post(url, json={**body, 'draft_token': 'invalid!'})).status_code == 400
            assert len(calls) == 1

    asyncio.run(scenario())


def test_document_receipt_survives_link_retarget(catalogue, monkeypatch, fake_chat_connection):
    from test_chat_context import capture_turns, router_at
    workspace, _, core = catalogue
    skill(core, 'research')
    (workspace / 'monday.md').write_text('# Monday')
    (workspace / 'tuesday.md').write_text('# Tuesday')
    link = workspace / 'current.md'
    link.symlink_to('monday.md')
    monkeypatch.setattr(appmod, 'chat_router', router_at(workspace))
    monkeypatch.setattr(appmod, 'setup_item', lambda board: None)
    calls = capture_turns(monkeypatch)
    body = {'item_id': 'doc:./current.md', 'invocation': {
        'skill_id': skills.invocation_catalogue(workspace, core)[0]['id']},
        'message': 'Review the note', 'draft_token': 'original'}

    async def scenario():
        async with AsyncClient(transport=ASGITransport(app=appmod.app), base_url='http://localhost') as client:
            async def post(**changes):
                return await client.post('/api/board/chat', json={**body, **changes})

            # Retarget before the first turn has even written its transcript.
            router = appmod.chat_router
            lock = router._topic_locks.setdefault('doc:monday.md', asyncio.Lock())
            async with lock:
                first = asyncio.create_task(post())
                async with asyncio.timeout(3):
                    while 'doc:monday.md' not in router.active_items():
                        await asyncio.sleep(0)
                link.unlink()
                link.symlink_to('tuesday.md')
                assert (await post()).status_code == 409
                assert not calls
            assert (await first).status_code == 200
            monkeypatch.setattr(appmod, 'chat_router', router_at(workspace))
            link.unlink()
            assert (await post(item_id='doc:current.md')).status_code == 204
            assert (await post(draft_token='new')).status_code == 404
            link.symlink_to('tuesday.md')
            assert (await post()).status_code == 204
            assert (await post(message='Different task')).status_code == 409
            assert len(calls) == 1
            assert (await post(draft_token='new')).status_code == 200
            assert len(calls) == 2 and 'tuesday.md' in calls[-1][1]

    asyncio.run(scenario())


@pytest.mark.parametrize('failure_point', ['session', 'session_runtime', 'cancel_skill', 'cancel_document', 'cancel_project', 'history_failure', 'spawn', 'pi_handshake', 'after_dispatch', 'mid_stream', 'actor_marker'])
def test_failed_invocation_replay(catalogue, monkeypatch, fake_chat_connection, failure_point):
    from roosta import ai_backend
    from test_chat_context import router_at

    workspace, _, core = catalogue
    skill(core, 'project-refresh')
    project = 'projects/pilot/README.md'
    readme = workspace / project
    readme.parent.mkdir(parents=True)
    readme.write_text('# Pilot')
    item = 'chat:0123456789ab'
    body = {'item_id': item, 'message': 'Refresh notes', 'invocation': {'project': project},
            'draft_token': 'draft', 'attempt_id': 'first-tab'}
    if failure_point == 'cancel_document':
        (workspace / 'current.md').symlink_to(project)
        body['item_id'] = 'doc:./current.md'
        item = 'doc:' + project
    if failure_point in ('cancel_skill', 'cancel_document'):
        body['invocation'] = {'skill_id': skills.invocation_catalogue(workspace, core)[0]['id']}
    cancelled_during_setup = failure_point in ('cancel_skill', 'cancel_document', 'cancel_project')
    setting_up = asyncio.Event()
    monkeypatch.setattr(appmod, 'chat_router', router_at(workspace))
    monkeypatch.setattr(appmod, 'setup_item', lambda board: None)
    dispatched = []

    async def stream(run, prompt):
        if run_first and failure_point == 'pi_handshake':
            run.backend = 'pi'
            yield '{"type":"extension_ui_request"}'
            raise ValueError('Could not launch')
        if failure_point == 'spawn' and run_first:
            raise OSError('Could not launch')
        run.prompt_dispatched = True
        dispatched.append(prompt)
        if run_first and failure_point == 'after_dispatch':
            raise ValueError('Provider stopped')
        reply = '<<<ERROR>>>{"reason":"Provider stopped"}' if run_first and failure_point == 'actor_marker' else 'Done.'
        yield json.dumps({'type': 'assistant', 'timestamp_ms': 1, 'message': {'content': [{'type': 'text', 'text': reply}]}})
        if run_first and failure_point == 'mid_stream':
            raise RuntimeError('Provider stopped')

    async def new_session(*args):
        if cancelled_during_setup and run_first:
            setting_up.set()
            await asyncio.Event().wait()
        if failure_point == 'session_runtime' and run_first:
            raise RuntimeError('Could not launch')
        if failure_point in ('session', 'history_failure') and run_first:
            raise ValueError('Could not launch')
        return str(uuid.uuid4())

    monkeypatch.setattr(ai_backend, 'stream', stream)
    monkeypatch.setattr(ai_backend, 'new_session', new_session)
    run_first = True

    async def scenario():
        nonlocal run_first
        async with AsyncClient(transport=ASGITransport(app=appmod.app), base_url='http://localhost') as client:
            async def post(**changes):
                return await client.post('/api/board/chat', json={**body, **changes},
                                         headers={'Roosta-Submission-Id': 'a' * 32})

            if failure_point == 'history_failure':
                def disk_full(*args):
                    raise OSError('disk full')
                with monkeypatch.context() as patch:
                    patch.setattr(type(appmod.chat_router._persistent_history), 'finish_invocation', disk_full)
                    first = await post()
            elif cancelled_during_setup:
                submitting = asyncio.create_task(post())
                await asyncio.wait_for(setting_up.wait(), 2)
                board = (await client.get('/api/board')).json()
                progress = board['chat_progress'][item]
                competing = await post(attempt_id='second-tab')
                assert competing.status_code == 409 and not submitting.done()
                assert appmod.chat_router.active_progress[item] == progress
                assert progress['attempt_id'] == 'first-tab' and progress['draft_token'] == body['draft_token']
                if failure_point == 'cancel_document':
                    assert progress['submitted_item_id'] == body['item_id']
                    assert body['item_id'] not in board['chat_progress']
                html = (Path(appmod.__file__).parent / 'static/assistant.html').read_text()
                menu = re.search(r'function refreshCancelTurn\(.*?\n\}', html, re.S)[0]
                click = re.search(r'if\(cancelTurn\) cancelTurn.onclick=.*?\n  \};', html, re.S)[0]
                request = subprocess.check_output(['node', '-e', menu + """
const assert=require('node:assert/strict'), activeId=process.argv[2], stream={};
const convos={[activeId]:{stream}}, chatProgress=JSON.parse(process.argv[1]);
let expanded=false, hidden=true;
const cancel={dataset:{},classList:{toggle(_,v){hidden=v;}}};
const toggle={dataset:{paneId:activeId},getAttribute:()=>String(expanded),classList:{toggle(){}}};
const document={getElementById:id=>id==='cancel-turn'?cancel:toggle,
  createElement:()=>({setAttribute(){},remove(){}})}, isHireId=()=>false;
const id=activeId, cancelTurn=cancel, contextToggle={focus(){}}, c={log:{appendChild(){}}};
function setContextMenu(){} function scrollLog(){} function load(){}
async function fetch(url,options){
  process.stdout.write(JSON.stringify([url,JSON.parse(options.body)]));
  return {ok:true};
}
""" + click + """
const [item,progress]=Object.entries(chatProgress)[0];
const {submission_id,...legacy}=progress; // PR #95 runner snapshot during provider setup.
chatProgress[item]=legacy;
stream._attemptId='other'; stream._submissionId='b'.repeat(32);
refreshCancelTurn(); assert.ok(hidden);
stream._attemptId='first-tab';
chatProgress[item]={...legacy,submitted_item_id:'doc:elsewhere.md'};
refreshCancelTurn(); assert.ok(hidden);
chatProgress[item]=legacy;
expanded=true;
refreshCancelTurn(); assert.equal(hidden,false);
assert.equal(cancel.dataset.itemId,item); assert.equal(cancel.dataset.run,progress.run_id);
expanded=false;
chatProgress[item]=progress;
stream._attemptId='other';
refreshCancelTurn(); assert.ok(hidden);
stream._attemptId='first-tab'; refreshCancelTurn(); assert.ok(hidden);
expanded=true;
stream._submissionId='a'.repeat(32);
refreshCancelTurn(); assert.equal(hidden,false);
const target={...cancel.dataset};
cancel.onclick();
chatProgress[target.itemId].run_id='later';
refreshCancelTurn(); assert.ok(hidden); assert.deepEqual(cancel.dataset,target);
""", json.dumps(board['chat_progress']), body['item_id']], text=True)
                url, payload = json.loads(request)
                assert payload == {'item_id': item}
                cancelled = await client.post(url, json=payload)
                assert cancelled.json() == {'cancelled': True}
                first = await submitting
            else:
                first = await post()
            run_first = False
            restored = router_at(workspace)
            monkeypatch.setattr(appmod, 'chat_router', restored)
            replay = await post(attempt_id='replay')
            header = 'Roosta-Invocation-Receipt'
            if failure_point == 'history_failure':
                assert header not in first.headers and header not in replay.headers
                assert first.status_code == replay.status_code == 503
                assert 'disk full' in first.json()['error']
                assert 'could not be verified' in replay.json()['error'] and not dispatched
                return
            edited = await post(message='Revised task')
            assert edited.status_code == 409 and header not in edited.headers
            assert replay.headers[header] == body['draft_token']
            if failure_point in ('after_dispatch', 'mid_stream', 'actor_marker'):
                reason = 'The Assistant could not finish this reply.' if failure_point == 'actor_marker' else 'Provider stopped'
                assert first.status_code == 200 and reason in first.text
                events = [json.loads(line[6:]) for line in first.text.splitlines() if line.startswith('data: ')]
                assert events[0]['kind'] == 'progress' and events[0]['attempt_id'] == 'first-tab'
                terminal, = (event for event in events if event['kind'] == 'error')
                assert terminal['invocation_failure'] == replay.json() == {'error': reason}
                assert replay.status_code == 503
                assert restored.conversation_history(item)[0]['invocation_failure'] == replay.json()
                retry = {'draft_token': 'fresh-token', 'message': 'Edited refresh'}
                assert (await post(**retry)).status_code == 409
                assert len(dispatched) == 1
                retry['item_id'] = 'chat:0123456789ac'
                assert (await post(**retry)).status_code == 200
                assert (await post(**retry)).status_code == 204
                assert len(dispatched) == 2 and 'Edited refresh' in dispatched[-1] and project in dispatched[-1]
                return
            assert first.status_code == replay.status_code == 503
            assert first.headers[header] == body['draft_token']
            failure = replay.json()
            assert failure == first.json()
            if cancelled_during_setup:
                assert 'interrupted' in failure['error']
                assert restored.conversation_history(item)[-1]['text'] == failure['error']
                assert failure.get('project') == body['invocation'].get('project')
            else:
                assert failure['error'] == 'Could not launch'
            assert restored.conversation_history(item)[0]['invocation_failure'] == failure
            assert not dispatched
            if failure_point not in ('cancel_skill', 'cancel_document'):
                assert (await post(draft_token='unrelated')).status_code == 409
            message = body['message'] if cancelled_during_setup else 'Revised task'
            retry = {'draft_token': failure['retry_token'], 'message': message}
            assert (await post(**retry)).status_code == 200
            assert (await post(**retry)).status_code == 204
            assert (await post()).json() == failure
            assert len(dispatched) == 1 and message in dispatched[0]
            if 'project' in body['invocation']:
                assert project in dispatched[0]

    asyncio.run(scenario())
