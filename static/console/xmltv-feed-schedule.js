(() => {
  const init = () => {
    const accelerate = document.getElementById('id_github_acceleration_enabled');
    const acceleratorRow = document.querySelector('.form-row.field-github_accelerators');
    if (accelerate && acceleratorRow) {
      const updateAccelerators = () => { acceleratorRow.hidden = !accelerate.checked; };
      accelerate.addEventListener('change', updateAccelerators);
      updateAccelerators();
    }
    const mode = document.getElementById('id_schedule_mode');
    if (!mode) return;
    const rows = {
      daily: document.querySelector('.form-row.field-schedule_times'),
      interval: [
        document.querySelector('.form-row.field-schedule_interval_value'),
        document.querySelector('.form-row.field-schedule_interval_unit'),
      ],
    };
    const update = () => {
      if (rows.daily) rows.daily.hidden = mode.value !== 'daily';
      rows.interval.forEach(row => { if (row) row.hidden = mode.value !== 'interval'; });
    };
    mode.addEventListener('change', update);
    update();
  };
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
