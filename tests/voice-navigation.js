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
