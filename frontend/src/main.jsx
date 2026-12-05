import React from "react";
import { createRoot } from "react-dom/client";
import App from "./App.jsx";
import "./styles.css";
import { configureAmplifyAuth, createAmplifyAdapter } from "./auth/amplify.js";
import { AuthProvider } from "./auth/AuthProvider.jsx";
import { getAuthConfig } from "./auth/config.js";

const config = getAuthConfig();
configureAmplifyAuth(config);
const adapter = createAmplifyAdapter();

createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <AuthProvider config={config} adapter={adapter}>
      <App />
    </AuthProvider>
  </React.StrictMode>,
);
