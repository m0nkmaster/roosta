import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from roosta import app, document_editor as editor


RAW = b"\xef\xbb\xbf---\r\ntitle: 'Minutes' # keep\r\ntags: [one, two]\r\n---\r\n# Notes\nBody  "


@pytest.fixture
def doc(tmp_path, monkeypatch):
    monkeypatch.setattr(app.paths, 'WORKSPACE', tmp_path)
    path = tmp_path / 'notes.md'
    path.write_bytes(RAW)
    return path


@pytest.fixture
def client():
    return TestClient(app.app, base_url='http://localhost', client=('127.0.0.1', 1234))


API = '/api/workspace/document-source'


def put(client, path, revision, content=b'Updated', **extra):
    return client.put(API, params={'path': path}, content=content, headers={
        'Content-Type': 'text/plain', 'If-Match': f'"{revision}"', **extra})


def test_raw_round_trip_and_permissions(doc, client):
    doc.chmod(0o640)
    first = client.get(API, params={'path': doc.name})
    assert first.status_code == 200 and first.headers['cache-control'] == 'no-store'
    assert first.json()['content'].encode() == RAW
    revision = first.json()['revision']
    changed = RAW.replace(b'Body', b'New body')
    assert put(client, doc.name, revision, changed).is_success
    assert doc.read_bytes() == changed and doc.stat().st_mode & 0o777 == 0o640
    assert put(client, doc.name, revision).status_code == 409


@pytest.mark.parametrize('name', ['../notes.md', '/tmp/notes.md', 'private/notes.md', '.roosta/doc.md',
                                  'code/notes.md', 'note.txt', 'link.md', 'folder/notes.md', 'hard.md'])
def test_path_policy_for_read_and_save(tmp_path, name, client, monkeypatch):
    root = tmp_path / 'workspace'
    root.mkdir()
    (tmp_path / 'notes.md').write_bytes(RAW)
    (root / 'link.md').symlink_to(tmp_path / 'notes.md')
    (root / 'folder').symlink_to(tmp_path, target_is_directory=True)
    os.link(tmp_path / 'notes.md', root / 'hard.md')
    monkeypatch.setattr(app.paths, 'WORKSPACE', root)
    for response in (client.get(API, params={'path': name}), put(client, name, 'a'*64)):
        assert response.status_code in (400, 403), response.text
    assert (tmp_path / 'notes.md').read_bytes() == RAW


def test_unavailable_or_stale(doc, client):
    rev = client.get(API, params={'path': doc.name}).json()['revision']
    doc.write_bytes(b'external')
    assert put(client, doc.name, rev).status_code == 409 and doc.read_bytes() == b'external'
    doc.chmod(0o400)
    assert put(client, doc.name, rev).status_code == 403
    assert client.get(API, params={'path': doc.name}).status_code == 403
    doc.unlink()
    assert put(client, doc.name, rev).status_code == 409
    assert client.get(API, params={'path': doc.name}).status_code == 404
    assert not doc.exists()


def test_local_request_and_input_bounds(doc, client):
    params = {'path': doc.name}
    rev = client.get(API, params=params).json()['revision']
    assert put(client, doc.name, rev, Origin='https://other.example').status_code == 403
    assert put(client, doc.name, rev, **{'Sec-Fetch-Site': 'cross-site'}).status_code == 403
    assert put(TestClient(app.app, base_url='http://localhost'), doc.name, rev).status_code == 403
    for invalid in ('', 'x'*65, rev.upper(), '*'):
        assert put(client, doc.name, invalid).status_code == 400
    assert put(client, doc.name, rev, **{'Content-Type': 'application/json'}).status_code == 415
    assert put(client, doc.name, rev, b'\xff').status_code == 415
    assert put(client, doc.name, rev, b'x'*(editor.MAX_DOCUMENT_BYTES+1)).status_code == 413
    assert doc.read_bytes() == RAW


def test_simultaneous_saves(doc):
    revision = editor.edit_document(doc.parent, doc.name)['revision']

    def save(content):
        try:
            editor.edit_document(doc.parent, doc.name, revision, content)
        except editor.EditError as error:
            return error.status
        return content

    with ThreadPoolExecutor(2) as pool:
        outcomes = list(pool.map(save, [b'first', b'second']))
    assert sorted(map(str, outcomes)) == sorted(map(str, [409, doc.read_bytes()]))
    assert not list(doc.parent.glob('.roosta-edit-*'))


@pytest.mark.parametrize('event', ['modify', 'delete', 'link', 'move-directory', 'disk-error'])
def test_changes_during_staging(tmp_path, monkeypatch, event):
    folder = tmp_path / 'notes'
    folder.mkdir()
    target = folder / 'a.md'
    target.write_bytes(RAW)
    other = tmp_path / 'outside'
    other.mkdir()
    (other / target.name).write_bytes(b'outside')
    rev = editor.edit_document(tmp_path, 'notes/a.md')['revision']

    def race(fd):
        if event == 'modify':
            target.write_bytes(b'newer')
        elif event == 'delete':
            target.unlink()
        elif event == 'link':
            target.unlink()
            target.symlink_to(other / target.name)
        elif event == 'move-directory':
            folder.rename(tmp_path / 'moved')
            folder.symlink_to(other, target_is_directory=True)
        else:
            raise PermissionError

    monkeypatch.setattr(os, 'fsync', race)
    with pytest.raises(editor.EditError) as caught:
        editor.edit_document(tmp_path, 'notes/a.md', rev, b'draft')
    assert caught.value.status in (403, 409)
    assert (other / target.name).read_bytes() == b'outside'
    assert not list(tmp_path.rglob('.roosta-edit-*'))
    if event == 'modify':
        assert target.read_bytes() == b'newer'
    elif event == 'delete':
        assert not target.exists()
    elif event == 'disk-error':
        assert target.read_bytes() == RAW


@pytest.mark.parametrize('race', ['overwrite', 'rename', 'delete', 'symlink', 'directory'])
def test_change_at_atomic_exchange(tmp_path, monkeypatch, race):
    folder = tmp_path / 'docs'
    folder.mkdir()
    target = folder / 'a.md'
    target.write_bytes(RAW)
    other = tmp_path / 'other.md'
    other.write_bytes(b'outside')
    rev = editor.edit_document(tmp_path, 'docs/a.md')['revision']
    exchange = editor.exchange

    def race_once(parent, temporary, name):
        monkeypatch.setattr(editor, 'exchange', exchange)
        if race == 'overwrite':
            target.write_bytes(b'last writer')
        elif race == 'rename':
            other.replace(target)
        elif race == 'delete':
            target.unlink()
        elif race == 'symlink':
            target.unlink()
            target.symlink_to(other)
        else:
            folder.rename(tmp_path / 'moved')
            folder.mkdir()
        exchange(parent, temporary, name)

    monkeypatch.setattr(editor, 'exchange', race_once)
    with pytest.raises(editor.EditError) as caught:
        editor.edit_document(tmp_path, 'docs/a.md', rev, b'local')
    assert caught.value.status == 409
    if race == 'overwrite':
        assert target.read_bytes() == b'last writer'
    elif race == 'rename':
        assert target.read_bytes() == b'outside'
    elif race == 'delete':
        assert not target.exists()
    elif race == 'symlink':
        assert target.is_symlink() and other.read_bytes() == b'outside'
    else:
        assert not target.exists() and (tmp_path / 'moved/a.md').read_bytes() == RAW
    assert not list(tmp_path.rglob('.roosta-edit-*'))


def set_metadata(path, kind, value):
    import subprocess
    import sys
    if sys.platform == 'darwin':
        command = (['xattr', '-w', 'com.roosta.test', value] if kind == 'xattr'
                   else ['chmod', '+a', f'everyone deny {value}'])
        subprocess.run([*command, str(path)], check=True)
        return
    if kind == 'acl' or not hasattr(os, 'setxattr'):
        pytest.skip('Linux ACLs are extended attributes, covered by the xattr case')
    try:
        os.setxattr(path, 'user.roosta.test', value.encode())
    except OSError:
        pytest.skip('This filesystem does not support user extended attributes')


def read_metadata(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        return editor.metadata(fd)
    finally:
        os.close(fd)


# Values: an xattr value, or a macOS ACL permission that cannot block the test's own reads or cleanup.
METADATA = {'xattr': ('original', 'racing'), 'acl': ('chown', 'writeextattr')}


@pytest.mark.parametrize('kind', METADATA)
def test_metadata_change_at_atomic_exchange_is_not_overwritten(tmp_path, monkeypatch, kind):
    target = tmp_path / 'a.md'
    target.write_bytes(RAW)
    first, racing = METADATA[kind]
    set_metadata(target, kind, first)
    staged = read_metadata(target)
    rev = editor.edit_document(tmp_path, 'a.md')['revision']
    exchange = editor.exchange
    expected = []

    def race_once(parent, temporary, name):
        # Lands after the pre-exchange ctime check, so only the post-exchange comparison can see it.
        monkeypatch.setattr(editor, 'exchange', exchange)
        set_metadata(target, kind, racing)
        expected.append(read_metadata(target))
        exchange(parent, temporary, name)

    monkeypatch.setattr(editor, 'exchange', race_once)
    with pytest.raises(editor.RevisionConflict):
        editor.edit_document(tmp_path, 'a.md', rev, b'local')
    assert read_metadata(target) == expected[0] != staged  # racer's metadata survives
    assert target.read_bytes() == RAW and not list(tmp_path.glob('.roosta-edit-*'))


@pytest.mark.parametrize('kind', METADATA)
def test_save_keeps_extended_metadata(tmp_path, kind):
    target = tmp_path / 'a.md'
    target.write_bytes(RAW)
    set_metadata(target, kind, METADATA[kind][0])
    before = read_metadata(target)
    rev = editor.edit_document(tmp_path, 'a.md')['revision']
    assert editor.edit_document(tmp_path, 'a.md', rev, b'local') == {'saved': True}
    assert read_metadata(target) == before and target.read_bytes() == b'local'


@pytest.mark.parametrize('kind', METADATA)
def test_metadata_change_on_either_exchanged_file_keeps_both(tmp_path, monkeypatch, kind):
    target = tmp_path / 'a.md'
    target.write_bytes(RAW)
    first, racing = METADATA[kind]
    set_metadata(target, kind, first)
    rev = editor.edit_document(tmp_path, 'a.md')['revision']
    exchange = editor.exchange
    expected = []

    def race_once(parent, temporary, name):
        monkeypatch.setattr(editor, 'exchange', exchange)
        exchange(parent, temporary, name)
        # Both files change metadata: recovery must neither swap back over the new one nor delete it.
        set_metadata(tmp_path / temporary, kind, racing)
        set_metadata(target, kind, racing)
        expected.append(read_metadata(target))

    monkeypatch.setattr(editor, 'exchange', race_once)
    with pytest.raises(editor.EditError) as caught:
        editor.edit_document(tmp_path, 'a.md', rev, b'local')
    retained, = tmp_path.glob('.roosta-edit-*')
    assert caught.value.status == 409 and retained.name in str(caught.value)
    assert target.read_bytes() == b'local' and read_metadata(target) == expected[0]
    assert retained.read_bytes() == RAW


@pytest.mark.parametrize('kind', METADATA)
def test_save_refuses_when_metadata_copy_silently_fails(tmp_path, monkeypatch, kind):
    target = tmp_path / 'a.md'
    target.write_bytes(RAW)
    set_metadata(target, kind, METADATA[kind][0])
    before = read_metadata(target)
    rev = editor.edit_document(tmp_path, 'a.md')['revision']
    # Simulates fcopyfile reporting success without copying anything.
    monkeypatch.setattr(editor, 'preserve_permissions', lambda source, fd, info: None)
    with pytest.raises(editor.EditError) as caught:
        editor.edit_document(tmp_path, 'a.md', rev, b'local')
    assert caught.value.status == 503
    assert target.read_bytes() == RAW and read_metadata(target) == before
    assert not list(tmp_path.glob('.roosta-edit-*'))


def darwin_xattr(fd, name, value=None):
    import ctypes
    call = (editor.LIBC.fremovexattr(fd, name, 0) if value is None
            else editor.LIBC.fsetxattr(fd, name, value, ctypes.c_size_t(len(value)), 0, 0))
    assert call == 0, ctypes.get_errno()


@pytest.mark.skipif(sys.platform != 'darwin', reason='macOS xattr copy policy')
@pytest.mark.parametrize('source', [b'source', None])
def test_save_keeps_attributes_the_kernel_will_not_copy(tmp_path, monkeypatch, source):
    import ctypes
    import errno
    import subprocess
    managed = b'com.roosta.managed'
    target = tmp_path / 'a.md'
    target.write_bytes(RAW)
    set_metadata(target, 'xattr', 'original')
    if source:
        subprocess.run(['xattr', '-w', managed, source, str(target)], check=True)
    rev = editor.edit_document(tmp_path, 'a.md')['revision']
    preserve, write, remove = editor.preserve_permissions, editor.LIBC.fsetxattr, editor.LIBC.fremovexattr

    def stage(source_fd, fd, info):
        preserve(source_fd, fd, info)
        # Stands in for the kernel attaching its own value to a new file, as with com.apple.provenance.
        assert write(fd, managed, b'kernel', ctypes.c_size_t(6), 0, 0) == 0

    def refuse(call):
        # Users cannot create a kernel-managed attribute, so the test supplies the kernel's EPERM refusal.
        def guarded(fd, name, *rest):
            if name == managed:
                ctypes.set_errno(errno.EPERM)
                return -1
            return call(fd, name, *rest)
        return guarded

    monkeypatch.setattr(editor, 'KERNEL_MANAGED', editor.KERNEL_MANAGED | {managed})
    monkeypatch.setattr(editor, 'preserve_permissions', stage)
    monkeypatch.setattr(editor.LIBC, 'fsetxattr', refuse(write))
    monkeypatch.setattr(editor.LIBC, 'fremovexattr', refuse(remove))
    assert editor.edit_document(tmp_path, 'a.md', rev, b'local') == {'saved': True}
    attrs = read_metadata(target)[0]
    assert attrs[b'com.roosta.test'] == b'original' and attrs[managed] == b'kernel'
    assert target.read_bytes() == b'local' and not list(tmp_path.glob('.roosta-edit-*'))


@pytest.mark.skipif(sys.platform != 'darwin', reason='macOS xattr copy policy')
def test_ordinary_attribute_refused_by_an_acl_fails_the_save(tmp_path, monkeypatch):
    import ctypes
    import errno
    target = tmp_path / 'a.md'
    target.write_bytes(RAW)
    set_metadata(target, 'xattr', 'original')
    before = read_metadata(target)
    rev = editor.edit_document(tmp_path, 'a.md')['revision']
    preserve, write = editor.preserve_permissions, editor.LIBC.fsetxattr

    def stage(source, fd, info):
        preserve(source, fd, info)
        darwin_xattr(fd, b'com.roosta.test')  # The copy dropped an ordinary attribute.

    def denied(fd, name, *rest):
        if name == b'com.roosta.test':  # As an ACL denying writeextattr would.
            ctypes.set_errno(errno.EACCES)
            return -1
        return write(fd, name, *rest)

    monkeypatch.setattr(editor, 'preserve_permissions', stage)
    monkeypatch.setattr(editor.LIBC, 'fsetxattr', denied)
    with pytest.raises(editor.EditError) as caught:
        editor.edit_document(tmp_path, 'a.md', rev, b'local')
    assert caught.value.status == 503
    assert target.read_bytes() == RAW and read_metadata(target) == before
    assert not list(tmp_path.glob('.roosta-edit-*'))


def test_darwin_read_refuses_an_oversized_length_before_allocating(monkeypatch):
    def unexpected(*args):
        raise AssertionError('allocated a buffer for an oversized attribute')

    monkeypatch.setattr(editor.ctypes, 'create_string_buffer', unexpected)
    with pytest.raises(editor.EditError) as caught:
        editor.darwin_read(lambda buffer, size: 1 << 40, limit=10)
    assert caught.value.status == 413


@pytest.mark.skipif(sys.platform != 'darwin', reason='macOS xattr API')
def test_save_refuses_oversized_metadata_and_keeps_the_original(tmp_path, monkeypatch):
    target = tmp_path / 'a.md'
    target.write_bytes(RAW)
    set_metadata(target, 'xattr', 'original')
    rev = editor.edit_document(tmp_path, 'a.md')['revision']
    read = editor.LIBC.fgetxattr

    def huge(fd, name, buffer, size, *rest):
        # Reports a resource-fork-sized value: the cumulative limit must refuse it unread.
        return editor.MAX_METADATA_BYTES if buffer is None and name == b'com.roosta.test' else read(fd, name, buffer, size, *rest)

    monkeypatch.setattr(editor.LIBC, 'fgetxattr', huge)
    with pytest.raises(editor.EditError) as caught:
        editor.edit_document(tmp_path, 'a.md', rev, b'local')
    assert caught.value.status == 413
    monkeypatch.undo()
    assert target.read_bytes() == RAW and read_metadata(target)[0][b'com.roosta.test'] == b'original'
    assert not list(tmp_path.glob('.roosta-edit-*'))


@pytest.mark.skipif(sys.platform != 'darwin', reason='macOS xattr copy policy')
def test_save_skips_attributes_the_copy_policy_never_preserves(tmp_path, monkeypatch):
    never = b'com.roosta.test#N'  # The N flag suffix means XATTR_FLAG_NEVER_PRESERVE.
    target = tmp_path / 'a.md'
    target.write_bytes(RAW)
    set_metadata(target, 'xattr', 'original')
    fd = os.open(target, os.O_RDWR)
    try:
        darwin_xattr(fd, never, b'skip')
    finally:
        os.close(fd)
    rev = editor.edit_document(tmp_path, 'a.md')['revision']
    preserve = editor.preserve_permissions

    def stage(source, fd, info):
        preserve(source, fd, info)
        if never in editor.metadata(fd)[0]:
            darwin_xattr(fd, never)  # As fcopyfile does when it honours the copy intent.

    monkeypatch.setattr(editor, 'preserve_permissions', stage)
    assert editor.edit_document(tmp_path, 'a.md', rev, b'local') == {'saved': True}
    attrs = read_metadata(target)[0]
    assert never not in attrs and attrs[b'com.roosta.test'] == b'original' and target.read_bytes() == b'local'


@pytest.mark.skipif(sys.platform != 'darwin', reason='macOS ACL API')
def test_acl_read_error_is_not_an_absent_acl(tmp_path, monkeypatch):
    import ctypes
    import errno
    target = tmp_path / 'a.md'
    target.write_bytes(RAW)
    assert read_metadata(target)[1] is None  # genuinely absent
    rev = editor.edit_document(tmp_path, 'a.md')['revision']

    def failing(fd, kind):
        ctypes.set_errno(errno.EIO)  # EACCES would surface as a 403 permission error instead
        return None

    monkeypatch.setattr(editor.LIBC, 'acl_get_fd_np', failing)
    with pytest.raises(OSError) as caught:
        read_metadata(target)
    assert caught.value.errno == errno.EIO
    with pytest.raises(editor.EditError) as failed:
        editor.edit_document(tmp_path, 'a.md', rev, b'local')
    assert failed.value.status == 503 and target.read_bytes() == RAW
    assert not list(tmp_path.glob('.roosta-edit-*'))


@pytest.mark.parametrize('before', [b'', b'abc'])
def test_darwin_read_retries_when_a_value_outgrows_its_buffer(before):
    import ctypes
    import errno
    value = [before]

    def call(buffer, size):
        # Kernel semantics: a NULL or zero-size read reports the size; a short buffer fails with ERANGE.
        current = value[0]
        if buffer is None or size == 0:
            value[0] = b'grown value'  # grows after the size query
            return len(current)
        if len(current) > size:
            ctypes.set_errno(errno.ERANGE)
            return -1
        ctypes.memmove(buffer, current, len(current))
        return len(current)

    assert editor.darwin_read(call) == b'grown value'


@pytest.mark.parametrize('moved', [False, True])
def test_interrupted_recovery_names_only_a_retained_file_it_can_find(tmp_path, monkeypatch, moved):
    folder = tmp_path / 'docs'
    folder.mkdir()
    (folder / 'a.md').write_bytes(RAW)
    rev = editor.edit_document(tmp_path, 'docs/a.md')['revision']
    exchange = editor.exchange
    home = tmp_path / ('moved' if moved else 'docs')

    def racing_exchange(parent, temporary, name):
        (folder / name).write_bytes(b'first writer')
        exchange(parent, temporary, name)
        if moved:
            folder.rename(home)
        (home / name).write_bytes(b'second writer')

    monkeypatch.setattr(editor, 'exchange', racing_exchange)
    with pytest.raises(editor.EditError) as caught:
        editor.edit_document(tmp_path, 'docs/a.md', rev, b'local')
    retained, = home.glob('.roosta-edit-*')
    assert caught.value.status == 409 and retained.read_bytes() == b'first writer'
    message = str(caught.value)
    assert retained.name in message
    # A moved folder must not be reported at its old path, where nothing was retained.
    assert ('docs/' + retained.name in message) is not moved


def test_retained_location_does_not_claim_a_move_when_the_path_cannot_be_checked(tmp_path, monkeypatch):
    def unreadable(root, path):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(editor, "parent_directory", unreadable)
    message = editor.retained_location(tmp_path, Path("docs/a.md"), None, ".roosta-edit-1")
    assert ".roosta-edit-1" in message and "moved" not in message


def test_edit_source_and_draft_preview():
    import subprocess

    script = (app.paths.STATIC_DIR / 'document-editor.js').read_text()
    subprocess.run(['node', '-e', script + r"""
const assert=require('node:assert/strict');
const front='\uFEFF---\r\ntitle: Test\r\n---\r\n';
for(const [before,after,expected] of [
  ['A\r\nB\nC\rD','A\nC\nD','A\r\nC\rD'],
  [front+'A\nB\rC',front.replaceAll('\r\n','\n')+'A\nC',front+'A\nC'],
  ['A\r\nB\nC\rD','A\nadded\nB\nC\nD','A\r\nadded\r\nB\nC\rD'],
  ['A\r\nB\nC\rD','A\nchanged\nC\nD','A\r\nchanged\nC\rD'],
]) assert.equal(editedSource(before,after),expected);

const parts=new Map();
const element=()=>({setAttribute(){},focus(){},replaceChildren(){},prepend(el){this.metadata=el;}});
const host={classList:{add(){}},querySelector(key){
  if(!parts.has(key)) parts.set(key,element());
  return parts.get(key);
}};
const window={addEventListener(){}}, document={createElement:element,querySelector:key=>host.querySelector(key)};
const raw=front+'A\nB\rC',saved=[];
const fetch=async(_,options)=>{
  if(options.method==='PUT') saved.push(options.body);
  return {ok:true,json:async()=>({content:raw,revision:'revision'})};
};
(async()=>{
  const rendered=[];
  const editor=documentEditor(host,element(),body=>{rendered.push(body);return '<p>Markdown</p>';},()=>{});
  editor.setPath('Notes.md');await parts.get('[data-edit]').onclick();
  const field=parts.get('textarea');
  field.value=raw.replace(/\r\n?/g,'\n').replace('A\nB\nC','A\nC');
  field.oninput();parts.get('[data-preview-draft]').onclick();
  assert.equal(rendered.at(-1),'A\nC'); // YAML never reaches the heading parser.
  assert.match(parts.get('article').metadata.textContent,/title: Test/);
  parts.get('[data-source]').onclick();
  assert.equal(field.value,front.replaceAll('\r\n','\n')+'A\nC');
  await parts.get('[data-save]').onclick();assert.deepEqual(saved,[front+'A\nC']);
  for(const text of ['---\nA paragraph\n---\nNext','---\ntitle: unfinished']){
    renderDraftPreview(element(),text,body=>{assert.equal(body,text);return '';});
  }
  const malformed=element();
  renderDraftPreview(malformed,'---\ntitle: [broken\n---\nBody',body=>{assert.equal(body,'Body');return '';});
  assert.match(malformed.metadata.textContent,/title: \[broken/);
})().catch(error=>{console.error(error);process.exitCode=1;});
"""], check=True)
