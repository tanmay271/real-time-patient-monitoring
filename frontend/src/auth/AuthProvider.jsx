import { createContext, useContext, useEffect, useState } from "react";
import { createAuthSession } from "./session.js";

const AuthContext = createContext(null);

export function AuthProvider({ config, adapter, children }) {
  const [state, setState] = useState(null);
  const [session] = useState(() =>
    createAuthSession({ config, adapter, onChange: setState }),
  );
  const { status, email, errorMessage, busy } = state ?? session.getState();
  const { signIn, signOut, getIdToken } = session;

  useEffect(() => {
    void session.restore();
  }, [session]);

  return (
    <AuthContext.Provider
      value={{ status, email, errorMessage, busy, signIn, signOut, getIdToken }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  return useContext(AuthContext);
}
