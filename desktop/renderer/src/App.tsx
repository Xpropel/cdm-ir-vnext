import { useEffect } from "react";
import { FixturePreview } from "./chat-dsh/FixturePreview";
import { Shell } from "./layout/Shell";
import { AxisGridSplash } from "./splash/AxisGridSplash";
import { bootstrap, finishSplash, useApp } from "./state/store";

function wantsChatRewriteFixture(): boolean {
  return new URLSearchParams(window.location.search).get("fixture") === "chat-rewrite";
}

export function App() {
  const { splashDone } = useApp();
  useEffect(() => {
    if (wantsChatRewriteFixture()) return;
    void bootstrap();
  }, []);
  if (wantsChatRewriteFixture()) return <FixturePreview />;
  if (!splashDone) return <AxisGridSplash onDone={finishSplash} />;
  return <Shell />;
}
