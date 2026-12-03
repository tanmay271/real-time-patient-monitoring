import { useAuth } from "../auth/AuthProvider.jsx";

export default function SignOutButton() {
  const { signOut } = useAuth();

  return <button type="button" onClick={signOut}>Sign out</button>;
}
