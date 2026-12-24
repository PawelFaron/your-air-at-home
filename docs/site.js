const english = document.documentElement.lang === "en"
const screenImage = document.getElementById('screen')
const topics = [...document.querySelectorAll('details[data-shot]')]
for (const topic of topics) {
  topic.addEventListener('toggle', () => {
    if (!topic.open) return
    for (const other of topics) if (other !== topic) other.open = false
    screenImage.src = 'assets/' + topic.dataset.shot + '.webp'
    screenImage.alt = topic.dataset.alt
  })
}
const slider = document.querySelector('#limit')
const reading = document.querySelector('#reading')
const verdict = document.querySelector('#verdict')
const example = document.querySelector('#example')
function render() {
  const high = Number(slider.value) < 42
  reading.value = slider.value
  slider.setAttribute('aria-valuetext', slider.value + (english ? ' micrograms per cubic metre' : ' mikrogramów na metr sześcienny'))
  verdict.textContent = english
    ? (high ? 'Above threshold' : 'At or below threshold')
    : high ? 'Próg przekroczony' : 'Poniżej progu lub na granicy'
  example.textContent = english
    ? 'The kitchen reads 42 µg/m³. ' + (high
      ? 'Your iPhone may send an alert outside quiet hours.'
      : 'This setting would not trigger a notification.')
    : 'W kuchni jest 42 µg/m³. ' + (high
    ? 'Poza godzinami ciszy iPhone może wyświetlić alert.'
    : 'Przy takim ustawieniu iPhone nie wyświetli alertu.')
  verdict.closest('.notice').classList.toggle('clear', !high)
}
slider.addEventListener('input',render)
render()
