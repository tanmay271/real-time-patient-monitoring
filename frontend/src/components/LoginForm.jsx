import { useAuth } from "../auth/AuthProvider.jsx";

export default function LoginForm() {
  const { busy, errorMessage, signIn } = useAuth();

  function handleSubmit(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const values = new FormData(form);
    form.elements.password.value = "";
    void signIn(values.get("email"), values.get("password"));
  }

  return (
    <form onSubmit={handleSubmit} aria-busy={busy}>
      <p>
        <label>
          Email address
          <input name="email" type="email" autoComplete="username" required />
        </label>
      </p>
      <p>
        <label>
          Password
          <input
            name="password"
            type="password"
            autoComplete="current-password"
            required
          />
        </label>
      </p>
      <button type="submit" disabled={busy}>
        {busy ? "Please wait…" : "Sign in"}
      </button>
      {errorMessage && <p role="alert">{errorMessage}</p>}
    </form>
  );
}
