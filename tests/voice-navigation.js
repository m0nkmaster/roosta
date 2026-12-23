// Runs inside the real voice host with a local microphone and Realtime transport fixture.
(async () => {
  const wait = async condition => {
    for (let i = 0; i < 200; i++) {
      if (condition()) return;
      await new Promise(resolve => setTimeout(resolve, 10));
    }
    throw Error('Timed out waiting for ' + condition + ' at ' + location.href + ' (frame ' + view.contentWindow.location.href + ', mic ' + mic()?.title + ', sessions ' + sessions + ', history ' + history.length + ')');
  };
  let sessions = 0, microphone, speaker, events, answer;
  window.Audio = class extends Audio {
    constructor() { super(); speaker = this; }
  };
  const remote = new RTCPeerConnection();
  remote.ondatachannel = e => { events = e.channel; };
  const getMic = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
  navigator.mediaDevices.getUserMedia = async options => {
    if (microphone) throw Error('Microphone requested twice');
    return microphone = await getMic(options);
  };
  window.fetch = async (url, options) => {
    if (url === '/api/voice/session') {
      sessions++;
      await new Promise(resolve => { answer = resolve; });
      return Response.json({token:'fixture', calls_url:'/answer'});
    }
    if (url === '/answer') {
      await remote.setRemoteDescription({type:'offer', sdp:options.body});
      const audio = remote.getReceivers().find(receiver => receiver.track.kind === 'audio').track;
      remote.addTrack(audio, new MediaStream([audio]));
      await remote.setLocalDescription(await remote.createAnswer());
      await wait(() => remote.iceGatheringState === 'complete');
      return new Response(remote.localDescription.sdp);
    }
    const board = {document: {items: [{id: 'a', title: 'Reply to Sam'}]},
      pending_approvals: {a: [{run_id: 'r1', kind: 'message', verb: 'Send', summary: 'Thank Sam', draft: 'Thanks [AI]', target: 'Sam'}]}};
    if (url === '/api/board' || url === '/api/board?thread=a') return Response.json(board);
    if (url === '/api/tasks/garden') return Response.json({name: 'Garden'});
    if (url === '/api/activity?limit=200') return Response.json([]);
    throw Error('Unexpected request ' + url);
  };
  const view = document.querySelector('iframe');
  const mic = () => view.contentDocument.querySelector('.workspace-voice');
  const liveAt = path => location.pathname === path && mic()?.dataset.state === 'live';
  let error = null;
  try {
    await wait(() => mic());
    mic().click();
    await wait(() => answer && mic()?.dataset.state === 'connecting');
    view.contentDocument.querySelector('a[href="/workspace"]').click();
    await wait(() => location.pathname === '/workspace' && mic()?.dataset.state === 'connecting');
    answer();
    await wait(() => liveAt('/workspace') && events?.readyState === 'open');
    history.back();
    await wait(() => liveAt('/assistant'));
    history.forward();
    await wait(() => liveAt('/workspace'));
    view.contentWindow.history.replaceState(null, '', '?file=notes.md');
    await wait(() => location.search === '?file=notes.md');
    events.send(JSON.stringify({type:'response.done', response:{output:[
      {type:'function_call', name:'show', arguments:'{"worker":"garden"}', call_id:'show-worker'}
    ]}}));
    await wait(() => liveAt('/runner') && location.search === '?task=garden');
    const outputs = {}, notes = [];
    events.onmessage = e => {
      const m = JSON.parse(e.data);
      if (m.item?.type === 'function_call_output') outputs[m.item.call_id] = JSON.parse(m.item.output);
      if (m.item?.role === 'system') notes.push(m.item.content[0].text);
    };
    const tool = (name, args, id) => events.send(JSON.stringify({type: 'response.done', response: {output: [
      {type: 'function_call', name, arguments: JSON.stringify(args), call_id: id}]}}));
    const at = (path, search) => liveAt(path) && view.contentWindow.location.search === search && view.contentDocument.readyState === 'complete';
    tool('item', {id: 'a'}, 'item-a');
    await wait(() => at('/assistant', '?item=a') && outputs['item-a']?.on_screen);
    const draft = view.contentDocument.body.appendChild(document.createElement('textarea'));
    draft.value = 'half-typed reply';
    tool('worker', {id: 'garden'}, 'worker-busy');
    await wait(() => outputs['worker-busy']);
    await new Promise(resolve => setTimeout(resolve, 100));
    if (outputs['worker-busy'].on_screen || !at('/assistant', '?item=a')) throw Error('Followed away from unsent typing');
    draft.remove();
    tool('worker', {id: 'garden'}, 'worker-free');
    await wait(() => at('/runner', '?task=garden') && outputs['worker-free'].on_screen);
    tool('approve', {run_id: 'r1'}, 'arm');
    await wait(() => at('/assistant', '?item=a') && outputs.arm?.confirm_first);
    tool('approve', {run_id: 'r1'}, 'same-turn');
    await wait(() => outputs['same-turn']);
    if (!outputs['same-turn'].confirm_first) throw Error('Approved without the user confirming');
    let pressed = false;
    const card = view.contentDocument.body.appendChild(document.createElement('div'));
    card.className = 'approval'; card.dataset.run = 'r1';
    card.innerHTML = '<div class="approval-buttons"><button class="aps">Send</button><button class="apc">Cancel</button></div>';
    card.querySelector('.aps').onclick = () => { pressed = true; card.querySelector('.approval-buttons').textContent = 'Sending…'; };
    events.send(JSON.stringify({type: 'input_audio_buffer.speech_started'}));
    events.send(JSON.stringify({type: 'input_audio_buffer.speech_stopped'}));
    window.confirm = () => false;
    tool('approve', {run_id: 'r1'}, 'dismissed');
    await wait(() => outputs.dismissed?.pressed === false);
    if (pressed) throw Error('Dismissed confirmation sent the draft');
    tool('approve', {run_id: 'r1'}, 'rearm');
    await wait(() => outputs.rearm?.confirm_first);
    events.send(JSON.stringify({type: 'input_audio_buffer.speech_started'}));
    events.send(JSON.stringify({type: 'input_audio_buffer.speech_stopped'}));
    window.confirm = text => text.includes('Sam') && text.includes('Thanks [AI]');
    tool('approve', {run_id: 'r1'}, 'confirmed');
    await wait(() => pressed && outputs.confirmed?.pressed);
    card.querySelector('.approval-buttons').textContent = 'Sent ✓';
    events.send(JSON.stringify({type: 'response.done', response: {output: []}}));
    await wait(() => notes.some(text => text.includes('finished: Sent ✓')));
    if (microphone.getAudioTracks()[0].readyState !== 'live' || speaker.srcObject?.getAudioTracks()[0]?.readyState !== 'live')
      throw Error('Navigation interrupted the call audio');
    mic().click();
    await wait(() => mic()?.dataset.state === 'idle');
    await wait(() => events.readyState === 'closed');
    if (sessions !== 1 || microphone.getAudioTracks()[0].readyState !== 'ended') throw Error('Wrong microphone lifetime');
  } catch (failure) { error = failure.message; }
  remote.close();
  navigator.sendBeacon('/result', JSON.stringify({error}));
})();
