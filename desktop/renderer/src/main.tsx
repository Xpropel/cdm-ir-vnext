import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { hydrateTheme } from "./state/store";
import { installErrorReporter } from "./telemetry/errorReporter";
import "./theme.css";

installErrorReporter();
hydrateTheme();

const root = document.getElementById("root");
if (!root) throw new Error("missing #root");
createRoot(root).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
