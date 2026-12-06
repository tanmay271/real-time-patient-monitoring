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
    <form className="login-form" onSubmit={handleSubmit} aria-busy={busy}>
      <label>
        <span>Email address</span>
        <input name="email" type="email" autoComplete="username" placeholder="you@example.com" required />
      </label>
      <label>
        <span>Password</span>
          <input
            name="password"
            type="password"
            autoComplete="current-password"
            required
          />
      </label>
      <button className="primary-button" type="submit" disabled={busy}>
        {busy ? "Please wait…" : "Sign in"}
      </button>
      {errorMessage && <p className="form-error" role="alert">{errorMessage}</p>}
    </form>
  );
}
