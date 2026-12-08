// The HTML installer links are the single source of the versioned URLs.
// Leave the Stable release fallback in place on unsupported devices.
const platform = `${navigator.userAgentData?.platform || ''} ${navigator.platform || ''} ${navigator.userAgent || ''}`;
// Mobile devices, ChromeOS and Linux ARM have no supported desktop installer.
const unsupported = /iPhone|iPad|iPod|Android|CrOS/i.test(platform) || (/Mac/i.test(platform) && navigator.maxTouchPoints > 1) || (/Linux/i.test(platform) && /\b(?:aarch64|arm\w*)\b/i.test(platform));
const os = unsupported ? null : /Win/i.test(platform) ? 'windows' : /Mac/i.test(platform) ? 'mac' : /Linux/i.test(platform) ? 'linux' : null;
const installers = document.querySelector('[data-other]');
if (os) {
  const installer = installers.querySelector(`[data-installer="${os}"]`);
  document.querySelectorAll('[data-download]').forEach(link => { link.href = installer.href; });
  document.querySelector('[data-platform]').textContent = installer.textContent;
  installer.remove();
}
const pieces = ['rnbqkbnr', 'pppppppp', '', '', '', '', 'PPPPPPPP', 'RNBQKBNR'];
for (const board of document.querySelectorAll('[data-board]')) {
  for (let row = 0; row < 8; row++) for (let col = 0; col < 8; col++) {
    const square = document.createElement('span');
    square.className = `square${(row + col) % 2 ? ' dark' : ''}`;
    const piece = pieces[row][col];
    if (piece) square.style.backgroundImage = `url(pieces/cburnett/${piece === piece.toUpperCase() ? 'w' : 'b'}${piece.toUpperCase()}.svg)`;
    square.setAttribute('aria-hidden', 'true');
    board.append(square);
  }
}
