// Runs beside the page, on the thread of its sound: takes what the microphone hears down to 16,000 samples a second and gives
// it on in pieces of 40 ms. It is loaded as it stands, so it is no TypeScript and imports nothing.
const RATE = 16_000, PIECE = 640;

registerProcessor("tap", class extends AudioWorkletProcessor {
  piece = new Int16Array(PIECE);
  held = 0;
  sum = 0;
  many = 0;
  due = 0;

  process([[wave]]) {
    for (const v of wave ?? []) {
      this.sum += v;
      this.many++;
      this.due += RATE / sampleRate;
      if (this.due < 1) continue;
      const mean = Math.max(-1, Math.min(1, this.sum / this.many)) * 32_767;
      // A headset may hear with fewer samples than are sent; then one stands for several.
      for (; this.due >= 1; this.due--) {
        this.piece[this.held++] = mean;
        if (this.held < PIECE) continue;
        this.port.postMessage(this.piece.slice().buffer);
        this.held = 0;
      }
      this.sum = this.many = 0;
    }
    return true;
  }
});
