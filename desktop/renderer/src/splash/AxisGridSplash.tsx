import { useEffect, useRef } from "react";

type Particle = { x: number; y: number; tx: number; ty: number };
const V = ["1", "2", "3", "4", "5", "6"];
const H = ["A", "B", "C", "D", "E", "F"];

export function AxisGridSplash({ onDone }: { onDone: () => void }) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const canvas = ref.current;
    const ctx = canvas?.getContext("2d");
    if (!canvas || !ctx) return;
    const css = getComputedStyle(document.documentElement);
    const accent = css.getPropertyValue("--cdm-accent").trim() || "#2ee6d6";
    const bg = css.getPropertyValue("--cdm-bg").trim() || "#070b12";
    const font = css.getPropertyValue("--cdm-font").trim() || "sans-serif";
    const fit = () => {
      const dpr = window.devicePixelRatio || 1;
      canvas.width = Math.floor(innerWidth * dpr);
      canvas.height = Math.floor(innerHeight * dpr);
      canvas.style.width = "100%";
      canvas.style.height = "100%";
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    };
    fit();
    const grid = () => ({ x0: innerWidth * 0.22, y0: innerHeight * 0.2, x1: innerWidth * 0.78, y1: innerHeight * 0.8 });
    const g0 = grid();
    const particles: Particle[] = [];
    V.forEach((_, i) => {
      const x = g0.x0 + ((g0.x1 - g0.x0) * i) / (V.length - 1);
      for (let n = 0; n < 2; n += 1) {
        particles.push({ x: Math.random() * innerWidth, y: Math.random() * innerHeight, tx: x, ty: g0.y0 + (g0.y1 - g0.y0) * (0.2 + n * 0.45) });
      }
    });
    H.forEach((_, i) => {
      const y = g0.y0 + ((g0.y1 - g0.y0) * i) / (H.length - 1);
      particles.push({ x: Math.random() * innerWidth, y: Math.random() * innerHeight, tx: g0.x0 + (g0.x1 - g0.x0) * (0.25 + (i % 2) * 0.4), ty: y });
    });
    const started = performance.now();
    let frame = 0;
    const bubble = (x: number, y: number, label: string, a: number) => {
      ctx.beginPath();
      ctx.arc(x, y, 11, 0, Math.PI * 2);
      ctx.strokeStyle = `rgba(46, 230, 214, ${0.7 * a})`;
      ctx.lineWidth = 1.2;
      ctx.stroke();
      ctx.fillStyle = `rgba(232, 238, 247, ${0.9 * a})`;
      ctx.font = `500 11px ${font}`;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(label, x, y + 0.5);
    };
    const tick = (now: number) => {
      const t = Math.min(1, (now - started) / 1200);
      const ease = 1 - (1 - t) ** 3;
      const fade = t > 0.82 ? 1 - (t - 0.82) / 0.18 : 1;
      const g = grid();
      ctx.fillStyle = bg;
      ctx.fillRect(0, 0, innerWidth, innerHeight);
      ctx.strokeStyle = accent;
      ctx.globalAlpha = 0.22 * fade * ease;
      ctx.lineWidth = 1;
      V.forEach((_, i) => {
        const x = g.x0 + ((g.x1 - g.x0) * i) / (V.length - 1);
        ctx.beginPath();
        ctx.moveTo(x, g.y0);
        ctx.lineTo(x, g.y1);
        ctx.stroke();
      });
      H.forEach((_, i) => {
        const y = g.y0 + ((g.y1 - g.y0) * i) / (H.length - 1);
        ctx.beginPath();
        ctx.moveTo(g.x0, y);
        ctx.lineTo(g.x1, y);
        ctx.stroke();
      });
      ctx.globalAlpha = fade;
      for (const p of particles) {
        ctx.fillStyle = accent;
        ctx.beginPath();
        ctx.arc(p.x + (p.tx - p.x) * ease, p.y + (p.ty - p.y) * ease, 1.6, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.fillStyle = accent;
      ctx.globalAlpha = 0.35 * (0.35 + 0.65 * Math.abs(Math.sin(t * Math.PI * 4))) * fade * ease;
      V.forEach((_, i) => {
        const x = g.x0 + ((g.x1 - g.x0) * i) / (V.length - 1);
        H.forEach((__, j) => {
          ctx.beginPath();
          ctx.arc(x, g.y0 + ((g.y1 - g.y0) * j) / (H.length - 1), 1.8, 0, Math.PI * 2);
          ctx.fill();
        });
      });
      ctx.globalAlpha = fade * ease;
      V.forEach((label, i) => bubble(g.x0 + ((g.x1 - g.x0) * i) / (V.length - 1), g.y1 + 22, label, fade * ease));
      H.forEach((label, i) => bubble(g.x0 - 22, g.y0 + ((g.y1 - g.y0) * i) / (H.length - 1), label, fade * ease));
      ctx.globalAlpha = fade;
      ctx.fillStyle = css.getPropertyValue("--cdm-text").trim() || "#e8eef7";
      ctx.font = `560 28px ${font}`;
      ctx.textAlign = "center";
      ctx.fillText("Cadh", innerWidth / 2, innerHeight / 2 - 8);
      ctx.fillStyle = css.getPropertyValue("--cdm-text-muted").trim() || "#8b97ab";
      ctx.font = `400 13px ${font}`;
      ctx.fillText("CAD Harness", innerWidth / 2, innerHeight / 2 + 18);
      ctx.globalAlpha = 1;
      if (t < 1) frame = requestAnimationFrame(tick);
      else onDone();
    };
    frame = requestAnimationFrame(tick);
    const onResize = () => fit();
    window.addEventListener("resize", onResize);
    const fallback = window.setTimeout(onDone, 1400);
    return () => {
      cancelAnimationFrame(frame);
      window.clearTimeout(fallback);
      window.removeEventListener("resize", onResize);
    };
  }, [onDone]);
  return <canvas ref={ref} className="cdm-splash" />;
}
