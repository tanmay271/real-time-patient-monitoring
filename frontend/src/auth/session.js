export const AUTH_STATUS = {
  CHECKING: "checking",
  SIGNED_OUT: "signed-out",
  SIGNED_IN: "signed-in",
  UNCONFIGURED: "unconfigured",
};

const CREDENTIAL_FAILURE_MESSAGE =
  "Sign-in failed. Check the email address and password, or ask the project owner to reset the account.";

export function describeSignInFailure(reason) {
  if (reason?.isSignedIn === false) return CREDENTIAL_FAILURE_MESSAGE;

  switch (reason?.name) {
    case "NotAuthorizedException":
    case "UserNotFoundException":
    case "UserNotConfirmedException":
    case "PasswordResetRequiredException":
    case "LimitExceededException":
      return CREDENTIAL_FAILURE_MESSAGE;
    case "TooManyRequestsException":
      return "Too many attempts. Wait a moment and try again.";
    default:
      return "Sign-in failed. Try again.";
  }
}

export function createAuthSession({ config, adapter, onChange }) {
  const signedOut = {
    status: AUTH_STATUS.SIGNED_OUT,
    email: null,
    errorMessage: null,
    busy: false,
  };
  let state = {
    ...signedOut,
    status: config ? AUTH_STATUS.CHECKING : AUTH_STATUS.UNCONFIGURED,
  };
  let generation = 0;
  let initialRestore;
  const pendingTokenReads = new Set();

  function update(nextState) {
    state = nextState;
    onChange?.(state);
  }

  async function restoreSession(started, errorMessage = null) {
    let session;
    try {
      session = await adapter.getSession();
    } catch {
      session = null;
    }
    if (started !== generation) return;

    update(
      session
        ? { ...signedOut, status: AUTH_STATUS.SIGNED_IN, email: session.email }
        : { ...signedOut, errorMessage },
    );
  }

  function restore() {
    if (state.status !== AUTH_STATUS.CHECKING) return;
    initialRestore ??= restoreSession(generation);
    return initialRestore;
  }

  async function signIn(email, password) {
    if (state.status !== AUTH_STATUS.SIGNED_OUT || state.busy) return;
    const started = generation;
    update({ ...signedOut, busy: true });

    let errorMessage;
    try {
      const result = await adapter.signIn(email, password);
      if (started !== generation) return;
      if (result?.isSignedIn === true) {
        await restoreSession(started);
        return;
      }
      errorMessage = CREDENTIAL_FAILURE_MESSAGE;
    } catch (reason) {
      errorMessage = describeSignInFailure(reason);
      if (reason?.name === "UserAlreadyAuthenticatedException" && started === generation) {
        await restoreSession(started, errorMessage);
        return;
      }
    }

    if (started === generation) update({ ...signedOut, errorMessage });
  }

  async function signOut() {
    if (!config) return;
    const pendingRestore = state.status === AUTH_STATUS.CHECKING ? initialRestore : undefined;
    const started = ++generation;
    update({ ...signedOut, busy: true });
    try {
      await adapter.signOut();
    } catch {
      // Still check for a remaining session if the first sign-out fails.
    }

    async function finishSignOut() {
      // A refresh already in flight can write tokens after the first sign-out.
      await Promise.allSettled(pendingTokenReads);
      try {
        if (started !== generation) return;
        const session = await adapter.getSession();
        if (session && started === generation) await adapter.signOut();
      } catch {
        // Keep the dashboard closed even if session cleanup fails.
      } finally {
        if (started === generation) update(signedOut);
      }
    }

    if (pendingRestore) {
      // Invalidate the startup restore immediately and check storage when it settles.
      void pendingRestore.then(finishSignOut);
      return;
    }
    await finishSignOut();
  }

  async function getIdToken() {
    if (state.status !== AUTH_STATUS.SIGNED_IN) return;
    const started = generation;
    const request = adapter.getSession();
    pendingTokenReads.add(request);
    let session;
    try {
      session = await request;
    } finally {
      pendingTokenReads.delete(request);
    }
    if (started !== generation) return;
    if (!session) {
      generation += 1;
      update(signedOut);
      throw new Error("The sign-in session has ended.");
    }

    return session.idToken;
  }

  return { getState: () => state, restore, signIn, signOut, getIdToken };
}
