import { FormEvent, useState } from "react";
import { api, Profile } from "./api";

const CITIES = ["Bengaluru", "Chennai", "Delhi", "Hyderabad", "Mumbai", "Pune"];
const DIETS = [["veg", "Vegetarian"], ["jain", "Jain"], ["eggetarian", "Eggetarian"], ["nonveg", "Non-vegetarian"]];
const ALLERGENS = [["peanut", "Peanuts"], ["tree_nut", "Tree nuts"], ["dairy", "Dairy"], ["gluten", "Gluten"], ["egg", "Egg"], ["soy", "Soy"], ["shellfish", "Shellfish"]];

type Draft = Omit<Profile, "email">;
const EMPTY: Draft = { name: "", address: "", city: "Bengaluru", diet: "veg", allergens: [], default_budget: null };

export function ProfileFields({ value, onChange }: { value: Draft; onChange: (v: Draft) => void }) {
  const set = (patch: Partial<Draft>) => onChange({ ...value, ...patch });
  const toggle = (a: string) =>
    set({ allergens: value.allergens.includes(a) ? value.allergens.filter((x) => x !== a) : [...value.allergens, a] });
  return (
    <>
      <label>Name<input value={value.name} maxLength={80} autoComplete="given-name" onChange={(e) => set({ name: e.target.value })} /></label>
      <div className="row">
        <label className="grow">Delivery address<input required value={value.address} maxLength={300} autoComplete="street-address" onChange={(e) => set({ address: e.target.value })} /></label>
        <label>City<select value={value.city} onChange={(e) => set({ city: e.target.value })}>{CITIES.map((c) => <option key={c}>{c}</option>)}</select></label>
      </div>
      <fieldset>
        <legend>What do you eat?</legend>
        <div className="choices">
          {DIETS.map(([id, label]) => (
            <label key={id} className="choice"><input type="radio" name="diet" checked={value.diet === id} onChange={() => set({ diet: id })} /><span>{label}</span></label>
          ))}
        </div>
      </fieldset>
      <fieldset>
        <legend>Allergies. Genie will never add these to your cart.</legend>
        <div className="choices">
          {ALLERGENS.map(([id, label]) => (
            <label key={id} className="choice warn"><input type="checkbox" checked={value.allergens.includes(id)} onChange={() => toggle(id)} /><span>{label}</span></label>
          ))}
        </div>
      </fieldset>
      <label>Usual budget per order, in rupees (optional)
        <input type="number" min={1} max={100000} inputMode="numeric" value={value.default_budget ?? ""} onChange={(e) => set({ default_budget: e.target.value ? Number(e.target.value) : null })} />
      </label>
    </>
  );
}

export function Welcome({ onSignedIn }: { onSignedIn: (p: Profile) => void }) {
  const [mode, setMode] = useState<"signup" | "login">("signup");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [draft, setDraft] = useState<Draft>(EMPTY);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      onSignedIn(mode === "signup" ? await api("POST", "/auth/signup", { email, password, profile: draft }) : await api("POST", "/auth/login", { email, password }));
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  }

  return (
    <main className="welcome">
      <section className="pitch">
        <p className="brand">Genie <span>by Twiggy</span></p>
        <h1>Tell Genie what you feel like eating.</h1>
        <p className="lede">It finds the dish, keeps out what you can't have, and shows you the bill before anything is ordered.</p>
        <div className="sample" aria-label="Example conversation">
          <p className="bubble user">Something spicy under ₹300 in 30 minutes, no peanuts</p>
          <p className="bubble">That's 1 × Mysore Masala Dosa: ₹272, arriving in about 19 minutes. Shall I place it?</p>
          <p className="bubble user">Make it two</p>
        </div>
      </section>
      <form className="panel" onSubmit={submit}>
        <h2>{mode === "signup" ? "Create your account" : "Log in"}</h2>
        <label>Email<input type="email" required value={email} autoComplete="email" onChange={(e) => setEmail(e.target.value)} /></label>
        <label>Password{mode === "signup" && ", 8 characters or more"}
          <input type="password" required minLength={mode === "signup" ? 8 : 1} value={password} autoComplete={mode === "signup" ? "new-password" : "current-password"} onChange={(e) => setPassword(e.target.value)} />
        </label>
        {mode === "signup" && <ProfileFields value={draft} onChange={setDraft} />}
        {error && <p className="error" role="alert">{error}</p>}
        <button className="primary" disabled={busy}>{mode === "signup" ? "Create account" : "Log in"}</button>
        <button type="button" className="link" onClick={() => { setMode(mode === "signup" ? "login" : "signup"); setError(""); }}>
          {mode === "signup" ? "I already have an account" : "Create an account instead"}
        </button>
      </form>
    </main>
  );
}
