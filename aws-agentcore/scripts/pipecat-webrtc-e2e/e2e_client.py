"""
Headless end-to-end test client for pipecat-examples/deployment/aws-agentcore-webrtc-kvs.

What it does:
  1. Polly synthesizes an English question -> /tmp/q.wav (6s silence + question + 12s silence)
  2. POST {BASE}/start -> sessionId + KVS TURN iceServers
  3. aiortc offer (audio sendrecv + video recvonly + DataChannel) -> POST /sessions/{sid}/api/offer
  4. On DataChannel open, send RTVI `client-ready` (WITHOUT THIS THE BOT NEVER SPEAKS)
  5. Print RTVI events (transcripts, bot speaking) and record agent audio -> /tmp/agent-reply.wav

Usage:
  pip install aiortc aiohttp boto3       # or run with the example's .venv
  BASE=http://localhost:7860 AWS_REGION=us-west-2 python e2e_client.py
"""
import asyncio, json, os, time, wave
import aiohttp, boto3
from aiortc import RTCPeerConnection, RTCSessionDescription, RTCConfiguration, RTCIceServer
from aiortc.contrib.media import MediaPlayer, MediaRecorder

BASE = os.getenv("BASE", "http://localhost:7860")
REGION = os.getenv("AWS_REGION", "us-west-2")
QUESTION = os.getenv("QUESTION", "Hi! What is the capital of France? Answer in one sentence.")
LISTEN_SECS = int(os.getenv("LISTEN_SECS", "30"))
RTVI_SHOW = {"bot-ready", "user-transcription", "bot-transcription", "bot-llm-text",
             "bot-tts-text", "bot-started-speaking", "bot-stopped-speaking", "error"}


def make_question_wav(path="/tmp/q.wav"):
    pcm = boto3.client("polly", region_name=REGION).synthesize_speech(
        Text=QUESTION, OutputFormat="pcm", SampleRate="16000", VoiceId="Joanna")["AudioStream"].read()
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        # leading silence lets the bot finish its greeting first
        w.writeframes(b"\0\0" * 16000 * 6 + pcm + b"\0\0" * 16000 * 12)
    return path


async def main():
    q = make_question_wav()
    async with aiohttp.ClientSession() as s:
        st = await (await s.post(f"{BASE}/start", json={"enableDefaultIceServers": True})).json()
        sid = st["sessionId"]
        ice = [RTCIceServer(urls=x["urls"], username=x.get("username"), credential=x.get("credential"))
               for x in st["iceConfig"]["iceServers"]]

        t0 = time.time()
        log = lambda m: print(f"[{time.time()-t0:5.1f}s] {m}")

        pc = RTCPeerConnection(RTCConfiguration(iceServers=ice))
        pc.addTrack(MediaPlayer(q).audio)
        pc.addTransceiver("video", direction="recvonly")
        rec = MediaRecorder("/tmp/agent-reply.wav")

        dc = pc.createDataChannel("chat", ordered=True)

        @dc.on("open")
        def _open():
            log("datachannel open -> send RTVI client-ready")
            dc.send(json.dumps({"label": "rtvi-ai", "type": "client-ready", "id": "c1",
                                "data": {"version": "1.0.0", "about": {"library": "aiortc"}}}))

        @dc.on("message")
        def _msg(m):
            try:
                j = json.loads(m)
            except Exception:
                return
            if j.get("type") in RTVI_SHOW:
                log(f"RTVI {j['type']}: {json.dumps(j.get('data'))[:150]}")

        @pc.on("track")
        def _track(tr):
            if tr.kind == "audio":
                rec.addTrack(tr)

        @pc.on("connectionstatechange")
        async def _state():
            log(f"pc state: {pc.connectionState}")

        await pc.setLocalDescription(await pc.createOffer())
        r = await s.post(f"{BASE}/sessions/{sid}/api/offer",
                         json={"sdp": pc.localDescription.sdp, "type": "offer"})
        ans = await r.json()
        # Key check: the agent side MUST offer `typ relay` candidates, otherwise ICE will hang
        relays = [l for l in ans["sdp"].splitlines() if "typ relay" in l]
        log(f"got answer {r.status}; agent relay candidates: {len(relays)}")
        for l in relays:
            print("   ", l)
        await pc.setRemoteDescription(RTCSessionDescription(sdp=ans["sdp"], type=ans["type"]))
        await rec.start()
        await asyncio.sleep(LISTEN_SECS)
        await rec.stop()
        await pc.close()


asyncio.run(main())
