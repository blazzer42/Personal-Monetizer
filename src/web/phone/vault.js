/* Decrypts the published data with the owner's code. Same format as src/utils/vault.py. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.Vault = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';
  const HEADER = 24, MAGIC = 'SVT1';
  const text = s => new TextEncoder().encode(s);
  const hex = b => [...b].map(x => x.toString(16).padStart(2, '0')).join('');

  function readHeader(buffer) {
    const b = new Uint8Array(buffer);
    if (b.length < HEADER || String.fromCharCode(...b.slice(0, 4)) !== MAGIC) throw new Error('format');
    return { iterations: new DataView(buffer).getUint32(4), salt: b.slice(8, HEADER), id: hex(b.slice(4, HEADER)) };
  }

  // The key cannot be read back from the browser, only used.
  async function derive(code, header) {
    const base = await crypto.subtle.importKey('raw', text(code.normalize('NFKC').trim()), 'PBKDF2', false, ['deriveKey']);
    return crypto.subtle.deriveKey({ name: 'PBKDF2', hash: 'SHA-256', salt: header.salt, iterations: header.iterations },
      base, { name: 'AES-GCM', length: 256 }, false, ['encrypt', 'decrypt']);
  }

  const decrypt = (key, bytes, label) =>
    crypto.subtle.decrypt({ name: 'AES-GCM', iv: bytes.slice(0, 12), additionalData: text(label) }, key, bytes.slice(12));

  async function encrypt(key, value, label) {
    const iv = crypto.getRandomValues(new Uint8Array(12));
    const body = new Uint8Array(await crypto.subtle.encrypt({ name: 'AES-GCM', iv, additionalData: text(label) }, key, text(value)));
    let raw = '';
    for (const part of [iv, body]) for (let i = 0; i < part.length; i += 8192) raw += String.fromCharCode(...part.subarray(i, i + 8192));
    return btoa(raw);
  }
  async function decryptText(key, b64, label) {
    return new TextDecoder().decode(await decrypt(key, Uint8Array.from(atob(b64), c => c.charCodeAt(0)), label));
  }

  async function openState(key, buffer) {
    const packed = await decrypt(key, new Uint8Array(buffer).slice(HEADER), 'state');
    return new Response(new Blob([packed]).stream().pipeThrough(new DecompressionStream('gzip'))).json();
  }

  /* The key stays on this device (IndexedDB) until "Verrouiller". */
  function db(mode, run) {
    return new Promise((resolve, reject) => {
      const open = indexedDB.open('studio-vault', 1);
      open.onupgradeneeded = () => open.result.createObjectStore('keys');
      open.onerror = () => reject(open.error);
      open.onsuccess = () => {
        const tx = open.result.transaction('keys', mode), req = run(tx.objectStore('keys'));
        tx.oncomplete = () => { open.result.close(); resolve(req.result); };
        tx.onerror = tx.onabort = () => { open.result.close(); reject(tx.error); };
      };
    });
  }
  const load = () => db('readonly', s => s.get('current')).catch(() => null);
  const save = record => db('readwrite', s => s.put(record, 'current')).catch(() => null); // private mode: asked again next time
  const forget = () => db('readwrite', s => s.delete('current')).catch(() => null);

  return { readHeader, derive, decrypt, encrypt, decryptText, openState, load, save, forget };
});
