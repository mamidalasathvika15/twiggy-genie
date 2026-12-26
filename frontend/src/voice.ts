import { useCallback, useEffect, useRef, useState } from "react";

// The browser's own speech engines: free, no key, and nothing extra to host.
type Recognition = {
  lang: string; interimResults: boolean; start(): void; stop(): void; abort(): void;
  onresult: ((e: { results: ArrayLike<ArrayLike<{ transcript: string }> & { isFinal: boolean }> }) => void) | null;
  onend: (() => void) | null; onerror: ((e: { error: string }) => void) | null;
};
const Ctor = (window as unknown as Record<string, new () => Recognition>);
const SpeechRecognition = Ctor.SpeechRecognition ?? Ctor.webkitSpeechRecognition;

export function useVoice(onPartial: (text: string) => void, onFinal: (text: string) => void) {
  const [listening, setListening] = useState(false);
  const [speakReplies, setSpeakReplies] = useState(false);
  const [problem, setProblem] = useState("");
  const recognition = useRef<Recognition | null>(null);
  const handlers = useRef({ onPartial, onFinal });
  handlers.current = { onPartial, onFinal };

  const toggleListening = useCallback(() => {
    if (recognition.current) return recognition.current.stop();
    if (!SpeechRecognition) return;
    const r = new SpeechRecognition();
    r.lang = "en-IN"; // understands Indian English and most Hinglish food words
    r.interimResults = true;
    let heard = "";
    r.onresult = (e) => {
      heard = Array.from(e.results).map((x) => x[0].transcript).join(" ").trim();
      handlers.current.onPartial(heard);
    };
    r.onerror = (e) => setProblem(e.error === "not-allowed" ? "Allow the microphone in your browser to speak your order." : "");
    r.onend = () => {
      recognition.current = null;
      setListening(false);
      if (heard) {
        setSpeakReplies(true); // you spoke, so Genie speaks back
        handlers.current.onFinal(heard);
      }
    };
    recognition.current = r;
    setProblem("");
    setListening(true);
    speechSynthesis?.cancel();
    r.start();
  }, []);

  const speak = useCallback((text: string) => {
    if (!("speechSynthesis" in window) || !text) return;
    speechSynthesis.cancel();
    const u = new SpeechSynthesisUtterance(text.replace(/₹([\d,]+)/g, "$1 rupees").replace(/×/g, ""));
    u.lang = "en-IN";
    speechSynthesis.speak(u);
  }, []);

  useEffect(() => {
    if (!speakReplies) speechSynthesis?.cancel();
  }, [speakReplies]);
  useEffect(() => () => recognition.current?.abort(), []);

  return { canListen: Boolean(SpeechRecognition), listening, toggleListening, speakReplies, setSpeakReplies, speak, problem };
}
