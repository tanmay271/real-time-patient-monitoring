export async function withIdToken(request, getIdToken) {
  if (getIdToken === undefined) return request;

  const token = await getIdToken();
  request.signal?.throwIfAborted();
  if (typeof token !== "string" || !token.trim()) {
    throw new Error("A sign-in session is required for this request.");
  }

  return { ...request, headers: { ...request.headers, Authorization: "Bearer " + token } };
}
