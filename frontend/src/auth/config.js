export function resolveAuthConfig(env) {
  const poolId = env?.VITE_COGNITO_USER_POOL_ID;
  const clientId = env?.VITE_COGNITO_USER_POOL_CLIENT_ID;
  if (typeof poolId !== "string" || typeof clientId !== "string") {
    return null;
  }

  const userPoolId = poolId.trim();
  const userPoolClientId = clientId.trim();
  if (
    userPoolId.length > 55 ||
    !/^us-east-1_[0-9a-zA-Z]+$/.test(userPoolId) ||
    !/^[\w+]{1,128}$/.test(userPoolClientId)
  ) {
    return null;
  }

  return { userPoolId, userPoolClientId };
}

export function getAuthConfig() {
  return resolveAuthConfig({
    VITE_COGNITO_USER_POOL_ID: import.meta.env.VITE_COGNITO_USER_POOL_ID,
    VITE_COGNITO_USER_POOL_CLIENT_ID: import.meta.env.VITE_COGNITO_USER_POOL_CLIENT_ID,
  });
}
