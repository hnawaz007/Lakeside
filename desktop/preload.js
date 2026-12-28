// Exposes two things to the page: the native file dialog, and the real path of a dropped file.
const { contextBridge, ipcRenderer, webUtils } = require('electron');
contextBridge.exposeInMainWorld('lakeside', {
  pick: () => ipcRenderer.invoke('pick-file'),
  pathOf: f => { try { return webUtils.getPathForFile(f); } catch { return ''; } },
});
