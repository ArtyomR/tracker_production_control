// Каркас интерфейса: автозакрытие flash-плашек (spec.md §11.3).
// Красные плашки ошибок не закрываются автоматически — они нужны
// при показе демо (текст дефицита должен оставаться видимым).
document.addEventListener('DOMContentLoaded', () => {
  // Защита от двойного сабмита: блокируем кнопки формы после отправки.
  document.addEventListener('submit', (e) => {
    const form = e.target;
    if (!(form instanceof HTMLFormElement)) return;
    setTimeout(() => {
      form.querySelectorAll('button[type="submit"]').forEach((b) => { b.disabled = true; });
    }, 0);
  });

  setTimeout(() => {
    document.querySelectorAll('.alert-dismissible.alert-success, .alert-dismissible.alert-warning').forEach((el) => {
      try { bootstrap.Alert.getOrCreateInstance(el).close(); } catch (e) { /* noop */ }
    });
  }, 10000);
});
