// Copies the microphone's samples to the page in blocks while recording (ADR-0051). It runs only
// while the owner holds or toggles the mic button, or has Hands-free on; the page stops the
// microphone when done.
class VoiceCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.block = new Float32Array(4096);
    this.filled = 0;
    this.port.onmessage = (event) => {
      // The last partial block, marked so the page knows nothing more is coming.
      if (event.data === "flush") {
        this.port.postMessage({ last: this.block.slice(0, this.filled) });
        this.filled = 0;
      }
    };
  }

  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (!channel) return true;
    // Tell the page once that sound is arriving, so it says "Recording" only from then on.
    if (!this.started) {
      this.started = true;
      this.port.postMessage("started");
    }
    let read = 0;
    while (read < channel.length) {
      const count = Math.min(channel.length - read, this.block.length - this.filled);
      this.block.set(channel.subarray(read, read + count), this.filled);
      this.filled += count;
      read += count;
      if (this.filled === this.block.length) {
        this.port.postMessage(this.block.slice());
        this.filled = 0;
      }
    }
    return true;
  }
}

registerProcessor("voice-capture", VoiceCapture);
