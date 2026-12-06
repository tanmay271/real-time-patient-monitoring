/*
 * Development-only layout preview for WEB-10.
 *
 * Renders the real <App> with a stand-in sign-in session and a stand-in API
 * so the layout can be checked at presentation resolutions without a stack,
 * a Cognito user or network access. Every value is synthetic. This module is
 * only loaded by layout-preview.html and is not in the production build.
 */
import React from "react";
import { createRoot } from "react-dom/client";
import App from "../App.jsx";
import { AuthProvider } from "../auth/AuthProvider.jsx";
import "../styles.css";
import { PREVIEW_API_BASE_URL, previewFetch } from "./previewData.js";

let previewSignedIn = !new URLSearchParams(window.location.search).has("signed_out");
const previewAdapter = {
  getSession: async () => previewSignedIn
    ? { email: "operator@example.test", idToken: "layout-preview" }
    : null,
  signIn: async () => { previewSignedIn = true; return { isSignedIn: true }; },
  signOut: async () => { previewSignedIn = false; },
};

window.fetch = previewFetch;

createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <AuthProvider config={{ preview: true }} adapter={previewAdapter}>
      <App apiBaseUrl={PREVIEW_API_BASE_URL} />
    </AuthProvider>
  </React.StrictMode>,
);
