// Animated waveform in the hero: bars drift gently, and a stretch in the middle
// (the "ad") fades out and the two halves close the gap, then it repeats.
(() => {
  const c = document.getElementById("wave");
  if (!c) return;
  const ctx = c.getContext("2d");
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const N = 41, AD0 = 17, AD1 = 24;
  let w, h, dpr;
  function size() {
    dpr = Math.min(devicePixelRatio || 1, 2);
    w = c.clientWidth; h = c.clientHeight;
    c.width = w * dpr; c.height = h * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }
  addEventListener("resize", size); size();
  const seed = Array.from({ length: N }, (_, i) => 0.35 + 0.65 * Math.abs(Math.sin(i * 1.7 + 0.4)));
  const ease = t => t < .5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
  function frame(ms) {
    const t = reduce ? 0 : ms / 1000;
    const cycle = reduce ? 1 : (t % 7) / 7;            // 7 s loop
    const cut = cycle < .35 ? 0 : cycle < .6 ? ease((cycle - .35) / .25) : cycle < .9 ? 1 : 1 - ease((cycle - .9) / .1);
    ctx.clearRect(0, 0, w, h);
    const adW = AD1 - AD0, pitch = w / (N - adW * cut + 1), bw = Math.max(3, pitch * .46);
    let x = pitch;
    for (let i = 0; i < N; i++) {
      const isAd = i >= AD0 && i < AD1;
      const live = 0.82 + 0.18 * Math.sin(t * 2.2 + i * .7);
      const bh = Math.max(bw, seed[i] * live * h * .9);
      if (isAd) {
        ctx.globalAlpha = 1 - cut;
        ctx.fillStyle = "#ff7864";
      } else {
        ctx.globalAlpha = 1;
        ctx.fillStyle = "#f3f1ff";
      }
      if (!isAd || cut < 1) {
        ctx.beginPath();
        ctx.roundRect(x - bw / 2, (h - bh) / 2, bw, bh, bw / 2);
        ctx.fill();
      }
      x += isAd ? pitch * (1 - cut) : pitch;
    }
    ctx.globalAlpha = 1;
    if (!reduce) requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);
})();
