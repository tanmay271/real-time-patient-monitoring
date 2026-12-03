import { Amplify } from "aws-amplify";
import { fetchAuthSession, signIn, signOut } from "aws-amplify/auth";

// Amplify clears the session for these refresh errors but may still throw.
const ENDED_SESSION_ERRORS = [
  "NotAuthorizedException",
  "TokenRevokedException",
  "UserNotFoundException",
  "PasswordResetRequiredException",
  "UserNotConfirmedException",
  "RefreshTokenReuseException",
];

export function configureAmplifyAuth(config) {
  if (!config) return false;

  const { userPoolId, userPoolClientId } = config;
  Amplify.configure({ Auth: { Cognito: { userPoolId, userPoolClientId } } });
  return true;
}

export function createAmplifyAdapter() {
  return {
    async getSession() {
      let session;
      try {
        session = await fetchAuthSession();
      } catch (error) {
        const errorName = error?.name;
        if (
          typeof errorName === "string" &&
          ENDED_SESSION_ERRORS.some((name) => errorName.startsWith(name))
        ) {
          return null;
        }
        throw error;
      }

      const idToken = session.tokens?.idToken;
      if (!idToken) return null;

      const { payload } = idToken;
      return {
        email:
          payload.email ?? payload.sub ?? payload["cognito:username"] ?? null,
        idToken: idToken.toString(),
      };
    },
    signIn: (email, password) => signIn({ username: email, password }),
    signOut: () => signOut(),
  };
}
