export function resolveApiBaseUrl(value) {
  if (typeof value !== "string") {
    return null;
  }

  const candidate = value.trim();
  if (
    !/^https:\/\/(?:\[[^/\\\s@?#{}]+\]|[^/\\\s@?#{}\[\]:]+)(?::\d+)?\/?$/i.test(
      candidate,
    )
  ) {
    return null;
  }

  let url;
  try {
    url = new URL(candidate);
  } catch {
    return null;
  }

  if (!url.hostname) {
    return null;
  }

  return url.origin;
}

export function getApiBaseUrl() {
  return resolveApiBaseUrl(import.meta.env.VITE_API_BASE_URL);
}
