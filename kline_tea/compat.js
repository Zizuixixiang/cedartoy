// Self-contained: the shell also installs this in the opaque frame before any game script.
function installTeaCompatibility() {
  const api = window.crypto;
  function install(target, name, implementation) {
    if (!target) return false;
    if (typeof target[name] === 'function') return true;
    try {
      Object.defineProperty(target, name, {configurable:true, value:implementation});
    } catch {
      try { target[name] = implementation; } catch { return false; }
    }
    return typeof target[name] === 'function';
  }
  if (!window.AbortController || !install(window.AbortSignal, 'timeout', ms => {
    const controller = new AbortController();
    setTimeout(() => controller.abort(), ms);
    return controller.signal;
  })) return false;
  if (!api || (typeof api.randomUUID !== 'function' && typeof api.getRandomValues !== 'function')) return false;
  return install(api, 'randomUUID', () => {
    const bytes = new Uint8Array(16);
    api.getRandomValues(bytes);
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    const hex = Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('');
    return [hex.slice(0,8),hex.slice(8,12),hex.slice(12,16),hex.slice(16,20),hex.slice(20)].join('-');
  });
}
