// Test-only ink distinguishes the three glyph runs in the final WebGL frame.
// Merely painting the textures (both are built on every device) is insufficient.
(() => {
    const output = parent.document.body.appendChild(parent.document.createElement('output'));
    output.id = 'result-' + innerWidth;
    output.textContent = 'no frame';
    const report = error => { output.textContent = 'Browser error: ' + error; };
    addEventListener('error', event => report(event.message || event.target.src), true);
    addEventListener('unhandledrejection', event => report(String(event.reason)));
    console.error = (...args) => report(args.join(' '));
    const ink = new Map([['DELIVER WOW', '#ff00ff'], ['DELIVER', '#00ff00'], ['WOW', '#00ffff']]);
    const paint = CanvasRenderingContext2D.prototype.fillText;
    CanvasRenderingContext2D.prototype.fillText = function (text, ...args) {
        this.save();
        if (ink.has(text)) this.fillStyle = ink.get(text);
        paint.call(this, text, ...args);
        this.restore();
    };

    addEventListener('DOMContentLoaded', () => {
        // Mutation observers run immediately after rendering, before WebGL clears its buffer.
        const stage = document.querySelector('[data-campus-3d]');
        new MutationObserver(() => {
            const canvas = stage.querySelector('canvas');
            if (!canvas?.checkVisibility({opacityProperty: true, visibilityProperty: true})) return;
            const {width, height} = canvas;
            const ctx = new OffscreenCanvas(width, height).getContext('2d');
            ctx.drawImage(canvas, 0, 0);
            const pixels = ctx.getImageData(0, 0, width, height).data;
            let wide = 0, upper = 0, lower = 0;
            for (let i = 0; i < pixels.length; i += 4) {
                const r = pixels[i], g = pixels[i + 1], b = pixels[i + 2];
                if (r > 190 && g < 65 && b > 190) wide++;
                if (r < 65 && g > 190 && b < 65) upper++;
                if (r < 65 && g > 190 && b > 190) lower++;
            }
            if (output.textContent.startsWith('Browser error')) return;
            // Ignore isolated pixels from anti-aliasing. A phone glyph run covers 100+ pixels.
            if (wide > 20 && upper < 20 && lower < 20) output.textContent = 'wide';
            else if (wide < 20 && upper > 20 && lower > 20) output.textContent = 'stacked';
            else output.textContent = JSON.stringify({wide, upper, lower});
        }).observe(stage, {attributes: true, attributeFilter: ['data-campus-3d-animating']});
    });
})();
