// Change this to true once SkillBot can be installed from the Microsoft Store.
const IN_STORE = false
const STORE = 'https://apps.microsoft.com/detail/9NHLNSW0V32D'
const DISCORD = 'https://discord.gg/hjUhu33uAn'
const calm = matchMedia('(prefers-reduced-motion: reduce)').matches

// --- the button that fits the visitor's computer -------------------------------------------
function system() {
  const name = `${navigator.userAgentData?.platform || ''} ${navigator.userAgent}`
  if (/android/i.test(name)) return 'phone'
  if (/iphone|ipad|ipod/i.test(name) || (/mac/i.test(name) && navigator.maxTouchPoints > 1)) return 'phone' // iPads say they are Macs
  if (/windows/i.test(name)) return 'windows'
  if (/mac/i.test(name)) return 'mac'
  if (/cros/i.test(name)) return 'chromebook'
  return /linux/i.test(name) ? 'linux' : ''
}

const os = system()
const names = { mac: 'Mac', linux: 'Linux', chromebook: 'Chromebook' }
for (const box of document.querySelectorAll('[data-get]')) {
  const link = box.querySelector('a'), label = link.querySelector('span'), note = box.querySelector('.note')
  if (names[os]) {
    label.textContent = `Coming soon for ${names[os]}`
    note.textContent = "SkillBot is for Windows 10 and 11 first. Join our Discord to hear when it's ready for you."
  } else if (os === 'phone') {
    label.textContent = 'Send to my computer'
    note.textContent = 'SkillBot runs on a computer with Windows 10 or 11.'
    link.href = location.href
    link.addEventListener('click', async event => {
      event.preventDefault()
      try {
        if (navigator.share) await navigator.share({ title: 'SkillBot', url: location.href.split('#')[0] })
        else { await navigator.clipboard.writeText(location.href.split('#')[0]); label.textContent = 'Link copied' }
      } catch { /* they closed the share sheet */ }
    })
  } else if (IN_STORE) {
    link.href = STORE
    link.classList.add('ready')
    label.textContent = os ? 'Get it for Windows' : 'Get it from the Microsoft Store'
    note.textContent = 'Free, from the Microsoft Store. For Windows 10 and 11.'
  } else link.href = DISCORD
}
document.querySelector(`[data-os="${os}"]`)?.classList.add('yours')

// --- the chat: real answers, word for word -------------------------------------------------
const doc = (repo, file, branch = 'main') => `<a href="https://github.com/AOSSIE-Org/${repo}/blob/${branch}/${file}">${repo} ${file}</a>`
const answers = {
  'How do I set up OrgExplorer?': document.getElementById('answer').innerHTML,
  'What does PictoPy do?': `<p>PictoPy is an open-source, privacy-first AI photo management application that runs entirely offline on your local machine. It features on-device face recognition, object detection, and smart search, with zero data leaving your machine.</p><p class="from">From: ${doc('PictoPy', 'docs/setup.md', 'dev')} · ${doc('PictoPy', 'README.md', 'dev')}</p>`,
  'How do I get an issue assigned to me?': "<p>I couldn't find this in the project docs. A maintainer may be able to help.</p>",
}
const $ = id => document.getElementById(id)
const wait = ms => new Promise(done => setTimeout(done, calm ? 0 : ms))
const tries = $('tries').querySelector('div')
let turn = 0

async function ask(question) {
  const mine = ++turn, box = $('typed'), log = $('log')
  for (const chip of tries.children) chip.setAttribute('aria-pressed', chip.textContent === question)
  box.textContent = ''
  for (const letter of calm ? [question] : question) {
    box.textContent += letter
    await wait(22)
    if (mine !== turn) return
  }
  await wait(280)
  if (mine !== turn) return
  box.textContent = 'question'
  log.classList.remove('in'); void log.offsetWidth; log.classList.add('in')
  $('question').textContent = question
  $('answer').innerHTML = '<p class="dots" aria-label="SkillBot is writing"><i></i><i></i><i></i></p>'
  await wait(1100)
  if (mine === turn) $('answer').innerHTML = answers[question]
}

for (const question of Object.keys(answers)) {
  const chip = document.createElement('button')
  chip.type = 'button'
  chip.textContent = question
  chip.setAttribute('aria-pressed', question === $('question').textContent)
  chip.onclick = () => ask(question)
  tries.append(chip)
}
$('tries').hidden = false

// --- the computer that can be switched off --------------------------------------------------
let shift = 0
$('power').onclick = async () => {
  const on = $('queue').dataset.on !== 'true', mine = ++shift, marks = [...$('queue').querySelectorAll('em')]
  $('queue').dataset.on = on
  $('power').setAttribute('aria-pressed', on)
  $('power').querySelector('b').textContent = on ? 'Computer on' : 'Computer off'
  if (!on) for (const mark of marks) { mark.textContent = 'Waiting'; mark.className = 'waiting' }
  else for (const mark of marks) {
    await wait(500)
    if (mine !== shift) return
    mark.textContent = 'Answered'; mark.className = ''
  }
}

// --- the switches: a week and a bill, each in two versions ------------------------------------
for (const group of document.querySelectorAll('.switch')) {
  const choices = group.querySelectorAll('button')
  for (const choice of choices) choice.onclick = () => {
    $(group.dataset.for).dataset.show = choice.value
    for (const other of choices) other.setAttribute('aria-pressed', other === choice)
  }
}

// --- how many people are on Discord right now ------------------------------------------------
fetch('https://discord.com/api/guilds/1022871757289422898/widget.json')
  .then(reply => reply.ok ? reply.json() : null)
  .then(info => { if (info?.presence_count) $('online').textContent = `${info.presence_count} people online now` })
  .catch(() => {})

// --- the things in the air follow the pointer a little ----------------------------------------
if (!calm && matchMedia('(pointer: fine)').matches) {
  const stage = document.querySelector('.stage')
  addEventListener('pointermove', event => {
    stage.style.setProperty('--x', event.clientX / innerWidth - .5)
    stage.style.setProperty('--y', event.clientY / innerHeight - .5)
  }, { passive: true })
}
