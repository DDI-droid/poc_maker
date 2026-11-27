import { useEffect, useRef, useState } from "react";
import { ApiError, api } from "./api";

/** Recordings stop by themselves after this long. */
export const MAX_RECORDING_S = 120;

export type DictationPhase = "idle" | "starting" | "recording" | "transcribing";

/** Why this page can't record, or null when it can. */
export function recordingUnsupported(): string | null {
  if (!window.isSecureContext) return "Voice input needs a secure page: open PoC Studio over https or on localhost.";
  if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
    return "This browser can't record audio.";
  }
  return null;
}

function pickMime(): string {
  for (const t of ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus", "audio/mp4"]) {
    if (MediaRecorder.isTypeSupported?.(t)) return t;
  }
  return "";  // the browser's default
}

function fileName(mime: string): string {
  return mime.includes("mp4") ? "speech.mp4" : mime.includes("ogg") ? "speech.ogg" : "speech.webm";
}

function micError(e: unknown): string {
  const name = e instanceof DOMException ? e.name : "";
  if (name === "NotAllowedError" || name === "SecurityError") {
    return "Microphone access was denied. Allow it for this site in the browser and try again.";
  }
  if (name === "NotFoundError" || name === "OverconstrainedError") return "No microphone found.";
  if (name === "NotReadableError") return "The microphone is busy in another app.";
  return `Couldn't start recording${e instanceof Error && e.message ? `: ${e.message}` : "."}`;
}

/**
 * Voice input for the chat composer: toggle() starts recording, toggle() again (or MAX_RECORDING_S) stops it, the
 * recording goes to /api/transcribe and onText gets the words. The microphone is released after every recording.
 */
export function useDictation(onText: (text: string) => void) {
  const [phase, setPhase] = useState<DictationPhase>("idle");
  const [seconds, setSeconds] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [canRetry, setCanRetry] = useState(false);
  const [unavailable, setUnavailable] = useState<string | null>(() => recordingUnsupported());
  const recorder = useRef<MediaRecorder | null>(null);
  const stream = useRef<MediaStream | null>(null);
  const timers = useRef<number[]>([]);
  const lastAudio = useRef<Blob | null>(null);
  const alive = useRef(true);
  const onTextRef = useRef(onText);
  onTextRef.current = onText;

  const clearTimers = () => {
    timers.current.forEach((t) => window.clearInterval(t));  // also clears timeouts (one id pool)
    timers.current = [];
  };
  const releaseMic = () => {
    stream.current?.getTracks().forEach((t) => t.stop());
    stream.current = null;
  };

  useEffect(() => {
    alive.current = true;
    return () => {  // leaving the page mid-recording: stop, release the mic, drop the result
      alive.current = false;
      clearTimers();
      if (recorder.current && recorder.current.state !== "inactive") recorder.current.stop();
      recorder.current = null;
      releaseMic();
    };
  }, []);

  const transcribe = async (audio: Blob) => {
    lastAudio.current = audio;
    setError(null);
    setCanRetry(false);
    setPhase("transcribing");
    try {
      const { text } = await api.transcribe(audio, fileName(audio.type));
      if (!alive.current) return;
      lastAudio.current = null;
      if (text.trim()) onTextRef.current(text.trim());
      else setError("No speech was recognised in that recording.");
    } catch (e) {
      if (!alive.current) return;
      if (e instanceof ApiError) {
        if (e.status === 501) {
          setUnavailable(e.message || "Voice input is not set up on this server.");
          lastAudio.current = null;
        }
        setError(e.message || `Transcription failed (HTTP ${e.status}).`);
        setCanRetry(e.status >= 500 && e.status !== 501);
      } else {
        setError("Couldn't reach PoC Studio to transcribe. Check the connection and retry.");
        setCanRetry(true);
      }
    } finally {
      if (alive.current) setPhase("idle");
    }
  };

  const stop = () => {
    const rec = recorder.current;
    if (rec && rec.state !== "inactive") rec.stop();
  };

  const start = async () => {
    setError(null);
    setCanRetry(false);
    if (unavailable) {
      setError(unavailable);
      return;
    }
    setPhase("starting");
    let media: MediaStream;
    try {
      media = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (e) {
      if (alive.current) {
        setError(micError(e));
        setPhase("idle");
      }
      return;
    }
    if (!alive.current) {
      media.getTracks().forEach((t) => t.stop());
      return;
    }
    stream.current = media;
    const mime = pickMime();
    let rec: MediaRecorder;
    try {
      rec = new MediaRecorder(media, mime ? { mimeType: mime } : undefined);
    } catch (e) {
      releaseMic();
      setError(micError(e));
      setPhase("idle");
      return;
    }
    const chunks: Blob[] = [];
    let failed = false;
    rec.ondataavailable = (ev) => { if (ev.data.size) chunks.push(ev.data); };
    rec.onerror = () => { failed = true; };
    rec.onstop = () => {
      clearTimers();
      releaseMic();
      recorder.current = null;
      if (!alive.current) return;
      const audio = new Blob(chunks, { type: rec.mimeType || mime || "audio/webm" });
      if (failed || audio.size === 0) {
        setError(failed ? "Recording failed. Try again." : "Nothing was recorded.");
        setPhase("idle");
        return;
      }
      void transcribe(audio);
    };
    recorder.current = rec;
    rec.start();
    const began = Date.now();
    setSeconds(0);
    setPhase("recording");
    timers.current.push(
      window.setInterval(() => setSeconds(Math.floor((Date.now() - began) / 1000)), 250),
      window.setTimeout(stop, MAX_RECORDING_S * 1000),
    );
  };

  const toggle = () => {
    if (phase === "recording") stop();
    else if (phase === "idle") void start();
  };

  const retry = () => {
    if (lastAudio.current && phase === "idle") void transcribe(lastAudio.current);
  };

  const dismiss = () => {
    setError(null);
    setCanRetry(false);
    lastAudio.current = null;
  };

  return { phase, seconds, error, canRetry, unavailable, toggle, retry, dismiss };
}
