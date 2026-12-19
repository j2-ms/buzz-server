// Node has Web Crypto but no IndexedDB. Model just the transactions used by the
// plugin and clone keys through the same structured-clone API as the browser.
export function installStorage(records = new Map()) {
  globalThis.indexedDB = {
    open() {
      const request = { result: { close() {}, transaction } };
      queueMicrotask(() => request.onsuccess());
      return request;
    },
  };
  return records;

  function transaction() {
    const tx = { objectStore: () => ({
      get(id) { return read(records.get(id)); },
      getAll() { return read([...records.values()]); },
      add(record) {
        if (records.has(record.id)) throw Error("Duplicate host");
        return this.put(record);
      },
      put(record) { records.set(record.id, structuredClone(record)); return { result: record.id }; },
      delete(id) { records.delete(id); },
    }) };
    function read(value) {
      const request = { result: structuredClone(value) };
      queueMicrotask(() => request.onsuccess?.());
      return request;
    }
    queueMicrotask(() => queueMicrotask(() => tx.oncomplete?.()));
    return tx;
  }
}
