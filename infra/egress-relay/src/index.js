/**
 * Hardened Cloudflare Worker HTTP GET Relay for www.topjobs.lk and xpress.jobs.
 * Zero external dependencies; relies strictly on Web Standards & Web Crypto API.
 */

const ALLOWED_HOSTS = new Set(["www.topjobs.lk", "xpress.jobs"]);
const DEFAULT_UPSTREAM_TIMEOUT_MS = 18000;
const MAX_REDIRECT_HOPS = 3;
const REDIRECT_STATUSES = new Set([301, 302, 303, 307, 308]);

const DESKTOP_USER_AGENT =
  "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";

const PASSTHROUGH_RESPONSE_HEADERS = [
  "content-type",
  "server",
  "retry-after",
  "cf-ray",
  "cache-control",
  "content-language",
  "x-amzn-errortype",
  "x-cache",
  "via",
];

// Rejects non-https, embedded userinfo (@), explicit ports (:443, :8443), and IPv6 brackets.
const STRICT_HTTPS_ORIGIN_RE = /^https:\/\/([^/?#:@]+)(?:[/?#]|$)/i;

const textEncoder = new TextEncoder();

async function timingSafeSecretEqual(provided, expected) {
  if (typeof provided !== "string" || typeof expected !== "string") {
    return false;
  }
  if (!provided || !expected) {
    return false;
  }
  const [hashA, hashB] = await Promise.all([
    crypto.subtle.digest("SHA-256", textEncoder.encode(provided)),
    crypto.subtle.digest("SHA-256", textEncoder.encode(expected)),
  ]);
  const bytesA = new Uint8Array(hashA);
  const bytesB = new Uint8Array(hashB);
  if (typeof crypto?.subtle?.timingSafeEqual === "function") {
    return crypto.subtle.timingSafeEqual(bytesA, bytesB);
  }
  let diff = 0;
  for (let i = 0; i < bytesA.length; i += 1) {
    diff |= bytesA[i] ^ bytesB[i];
  }
  return diff === 0;
}

function makeRelayErrorResponse(status, errorCode, message, startedAt) {
  const elapsedMs = Math.max(0, Math.round(Date.now() - startedAt));
  return new Response(message, {
    status,
    headers: {
      "Content-Type": "text/plain; charset=utf-8",
      "X-Relay-Mode": "cf-worker",
      "X-Relay-Error": errorCode,
      "X-Relay-Elapsed-Ms": String(elapsedMs),
    },
  });
}

function validateTargetUrl(rawUrl) {
  if (typeof rawUrl !== "string") {
    return { ok: false, status: 400, errorCode: "bad_request", message: "Missing target URL" };
  }
  const trimmed = rawUrl.trim();
  if (!trimmed || /[\r\n\t\x00-\x1f]/.test(trimmed)) {
    return { ok: false, status: 400, errorCode: "bad_request", message: "Malformed target URL" };
  }

  let parsed;
  try {
    parsed = new URL(trimmed);
  } catch {
    return { ok: false, status: 400, errorCode: "bad_request", message: "Malformed target URL" };
  }

  if (parsed.protocol !== "https:") {
    return {
      ok: false,
      status: 403,
      errorCode: "target_rejected",
      message: "Only HTTPS targets are allowed",
    };
  }
  if (parsed.username || parsed.password || parsed.port !== "") {
    return {
      ok: false,
      status: 403,
      errorCode: "target_rejected",
      message: "Userinfo and explicit ports are not allowed",
    };
  }
  const match = STRICT_HTTPS_ORIGIN_RE.exec(trimmed);
  if (!match) {
    return {
      ok: false,
      status: 403,
      errorCode: "target_rejected",
      message: "Target origin format rejected",
    };
  }

  const host = parsed.hostname.toLowerCase();
  if (!ALLOWED_HOSTS.has(host)) {
    return {
      ok: false,
      status: 403,
      errorCode: "target_rejected",
      message: "Target host is not allowlisted",
    };
  }

  return { ok: true, url: trimmed, host, parsed };
}

function buildUpstreamHeaders(incomingHeaders, targetHost) {
  const out = new Headers();
  const accept = incomingHeaders.get("accept");
  if (accept) {
    out.set("Accept", accept);
  } else {
    out.set("Accept", "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8");
  }

  const acceptLanguage = incomingHeaders.get("accept-language");
  out.set("Accept-Language", acceptLanguage || "en-US,en;q=0.9");
  out.set("User-Agent", DESKTOP_USER_AGENT);

  const callerReferer = incomingHeaders.get("referer");
  let safeReferer = `https://${targetHost}/`;
  if (callerReferer) {
    const validatedRef = validateTargetUrl(callerReferer);
    if (validatedRef.ok) {
      safeReferer = validatedRef.url;
    }
  }
  out.set("Referer", safeReferer);
  return out;
}

function parseTimeoutMs(env) {
  const raw = env && env.UPSTREAM_TIMEOUT_MS !== undefined ? Number(env.UPSTREAM_TIMEOUT_MS) : NaN;
  if (Number.isFinite(raw) && raw > 0 && raw <= 30000) {
    return Math.round(raw);
  }
  return DEFAULT_UPSTREAM_TIMEOUT_MS;
}

async function fetchWithBoundedTimeout(url, headers, timeoutMs) {
  const controller = new AbortController();
  const timerId = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, {
      method: "GET",
      headers,
      redirect: "manual",
      signal: controller.signal,
    });
  } finally {
    clearTimeout(timerId);
  }
}

export default {
  async fetch(request, env) {
    const startedAt = Date.now();

    const providedKey = request.headers.get("X-Relay-Key") || "";
    const expectedKey = env && typeof env.RELAY_SECRET === "string" ? env.RELAY_SECRET : "";
    const authorized = await timingSafeSecretEqual(providedKey, expectedKey);
    if (!authorized) {
      return makeRelayErrorResponse(401, "auth_error", "Unauthorized", startedAt);
    }

    if (request.method !== "GET") {
      return makeRelayErrorResponse(405, "method_not_allowed", "Method Not Allowed", startedAt);
    }

    const reqUrl = new URL(request.url);
    const paramKeys = Array.from(reqUrl.searchParams.keys());
    const urlValues = reqUrl.searchParams.getAll("url");
    if (urlValues.length !== 1 || paramKeys.length !== 1) {
      return makeRelayErrorResponse(
        400,
        "bad_request",
        "Request must provide a single encoded url query parameter",
        startedAt,
      );
    }

    const initialCheck = validateTargetUrl(urlValues[0]);
    if (!initialCheck.ok) {
      return makeRelayErrorResponse(
        initialCheck.status,
        initialCheck.errorCode,
        initialCheck.message,
        startedAt,
      );
    }

    const timeoutMs = parseTimeoutMs(env);
    let currentUrl = initialCheck.url;
    let currentHost = initialCheck.host;
    let upstreamResponse = null;

    for (let hop = 0; hop <= MAX_REDIRECT_HOPS; hop += 1) {
      const elapsedSoFar = Date.now() - startedAt;
      const remainingMs = timeoutMs - elapsedSoFar;
      if (remainingMs <= 0) {
        return makeRelayErrorResponse(524, "upstream_timeout", "Upstream timeout", startedAt);
      }

      const upstreamHeaders = buildUpstreamHeaders(request.headers, currentHost);
      try {
        upstreamResponse = await fetchWithBoundedTimeout(currentUrl, upstreamHeaders, remainingMs);
      } catch (err) {
        const isAbort = err && (err.name === "AbortError" || /abort|timeout/i.test(String(err.message || "")));
        if (isAbort) {
          return makeRelayErrorResponse(524, "upstream_timeout", "Upstream timeout", startedAt);
        }
        return makeRelayErrorResponse(502, "upstream_error", "Upstream fetch failed", startedAt);
      }

      if (REDIRECT_STATUSES.has(upstreamResponse.status)) {
        const location = upstreamResponse.headers.get("location");
        if (!location || hop >= MAX_REDIRECT_HOPS) {
          return makeRelayErrorResponse(
            403,
            "target_rejected",
            "Upstream redirect rejected",
            startedAt,
          );
        }
        let resolvedRedirect;
        try {
          resolvedRedirect = new URL(location, currentUrl).toString();
        } catch {
          return makeRelayErrorResponse(
            403,
            "target_rejected",
            "Malformed upstream redirect",
            startedAt,
          );
        }
        const redirectCheck = validateTargetUrl(resolvedRedirect);
        if (!redirectCheck.ok) {
          return makeRelayErrorResponse(
            403,
            "target_rejected",
            "Redirect target is not allowlisted",
            startedAt,
          );
        }
        currentUrl = redirectCheck.url;
        currentHost = redirectCheck.host;
        continue;
      }

      break;
    }

    const bodyBuffer = await upstreamResponse.arrayBuffer();
    const elapsedMs = Math.max(0, Math.round(Date.now() - startedAt));
    const responseHeaders = new Headers();

    for (const headerName of PASSTHROUGH_RESPONSE_HEADERS) {
      const value = upstreamResponse.headers.get(headerName);
      if (value !== null) {
        responseHeaders.set(headerName, value);
      }
    }

    responseHeaders.set("X-Relay-Mode", "cf-worker");
    responseHeaders.set("X-Relay-Upstream-Status", String(upstreamResponse.status));
    responseHeaders.set("X-Relay-Elapsed-Ms", String(elapsedMs));

    return new Response(bodyBuffer, {
      status: upstreamResponse.status,
      headers: responseHeaders,
    });
  },
};
