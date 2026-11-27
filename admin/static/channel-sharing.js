document.addEventListener('DOMContentLoaded', () => {
  const form = document.querySelector('[data-channel-share-form]');
  if (form) {
    const rows = [...form.querySelectorAll('[data-share-channel-row]')];
    const syncRow = (row, newlyIncluded = false) => {
      const included = row.querySelector('[data-channel-included]');
      const options = [...row.querySelectorAll('input:not([data-channel-included])')];
      options.forEach((option) => { option.disabled = !included.checked; });
      row.classList.toggle('is-disabled', !included.checked);
      if (newlyIncluded && included.checked) {
        row.querySelector('input[name="uplinks"]').checked = true;
        const primary = row.querySelector('input[name="primary"]');
        if (!form.querySelector('input[name="primary"]:checked') || included.value === 'SFNarrow') {
          primary.checked = true;
        }
      }
      if (!included.checked) options.forEach((option) => { option.checked = false; });
    };
    rows.forEach((row) => {
      syncRow(row);
      row.querySelector('[data-channel-included]').addEventListener('change', () => syncRow(row, true));
      const position = row.querySelector('input[name="positions"]');
      const precise = row.querySelector('input[name="precise_positions"]');
      precise.addEventListener('change', () => {
        if (precise.checked) position.checked = true;
      });
      position.addEventListener('change', () => {
        if (!position.checked) precise.checked = false;
      });
    });
  }

  const copyButton = document.querySelector('[data-copy-share]');
  const urlInput = document.querySelector('[data-share-url]');
  const status = document.querySelector('[data-copy-status]');
  if (copyButton && urlInput) copyButton.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(urlInput.value);
    } catch (_) {
      urlInput.select();
      document.execCommand('copy');
    }
    if (status) status.textContent = 'Enlace copiado.';
  });
});
