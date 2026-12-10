// Searchable folder picker (templates/dashboard/widgets/folder_picker.html).
//
// One hidden input carries the chosen folder id. The filter box has no name and
// keeps its key events to itself, so a form that autosaves on change/keyup only
// hears about a folder once one is actually picked.

// o' / o‘ / o’ / o` / oʻ / oʼ / o´ (and g' …) are all typed for the same letter.
// Same rules as the student app's search (src/components/vocab/search.js).
const APOSTROPHES = /['‘’`ʻʼ´ʹ′]/g

function normalizeFolderText(text) {
  return String(text ?? '')
    .normalize('NFKD')
    .replace(/[̀-ͯ]/g, '')
    .toLowerCase()
    .replace(APOSTROPHES, '')
    .replace(/\s+/g, ' ')
    .trim()
}

// Every typed word has to appear; titles that start with the query come first.
function filterFolders(options, query) {
  const q = normalizeFolderText(query)
  if (!q) return options
  const words = q.split(' ')
  const hits = []
  options.forEach((option, index) => {
    const title = normalizeFolderText(option.title)
    if (!words.every((word) => title.includes(word))) return
    hits.push({ option, rank: title.startsWith(q) ? 0 : title.includes(q) ? 1 : 2, index })
  })
  hits.sort((a, b) => a.rank - b.rank || a.index - b.index)
  return hits.map((hit) => hit.option)
}

function csrfToken() {
  const field = document.querySelector('[name=csrfmiddlewaretoken]')
  if (field) return field.value
  try {
    return JSON.parse(document.body.getAttribute('hx-headers') || '{}')['X-CSRFToken'] || ''
  } catch {
    return ''
  }
}

window.normalizeFolderText = normalizeFolderText
window.filterFolders = filterFolders

document.addEventListener('alpine:init', () => {
  window.Alpine.data('folderPicker', (config) => ({
    open: false,
    query: '',
    active: 0,
    error: '',
    creating: false,
    options: config.options,
    value: config.value ?? '',
    skill: config.skill,

    init() {
      const source = config.skillSource && document.getElementById(config.skillSource)
      if (source) {
        this.skill = source.value
        source.addEventListener('change', () => {
          this.skill = source.value
          // A folder of the other skill can't stay chosen. Written to the input
          // straight away: an autosaving form reads it in this same event.
          if (!this.choices().some((option) => option.id === this.value)) this.set(config.noneValue, false)
        })
      }
      const form = this.$refs.input.form
      if (form && this.$refs.input.hasAttribute('data-required')) {
        form.addEventListener('submit', (event) => {
          if (this.value) return
          event.preventDefault()
          this.error = 'Papkani tanlang.'
          this.show()
        })
      }
    },

    // What may be chosen: "Papkasiz" first, then this skill's folders.
    choices() {
      const own = this.options.filter((option) => !this.skill || option.skill === this.skill)
      return [{ id: config.noneValue, title: config.noneLabel, none: true }, ...own]
    },

    results() {
      const found = filterFolders(this.choices(), this.query)
      const typed = this.query.trim()
      const exact = found.some((option) => normalizeFolderText(option.title) === normalizeFolderText(typed))
      if (typed && !exact && this.skill) {
        found.push({ id: '__new__', title: `+ “${typed}” papkasini yaratish`, create: true })
      }
      return found
    },

    selected() {
      return this.choices().find((option) => option.id === this.value)
    },

    label() {
      return this.selected()?.title ?? config.placeholder
    },

    show() {
      this.open = true
      const index = this.results().findIndex((option) => option.id === this.value)
      this.active = Math.max(index, 0)
      this.$nextTick(() => this.$refs.search.focus())
    },

    toggle() {
      this.open ? this.close() : this.show()
    },

    close(refocus = false) {
      this.open = false
      this.query = ''
      if (refocus) this.$nextTick(() => this.$el.querySelector('button').focus())
    },

    move(step) {
      const total = this.results().length
      if (!total) return
      this.active = (this.active + step + total) % total
      this.$nextTick(() => {
        const row = this.$el.querySelectorAll('[role=option]')[this.active]
        row?.scrollIntoView({ block: 'nearest' })
      })
    },

    set(id, notify = true) {
      this.value = id
      this.error = ''
      this.$refs.input.value = id
      if (notify) this.$refs.input.dispatchEvent(new Event('change', { bubbles: true }))
    },

    async choose(index) {
      const option = this.results()[index]
      if (!option) return
      if (option.create) return this.create(this.query.trim())
      this.set(option.id)
      this.close(true)
    },

    async create(title) {
      if (this.creating) return
      this.creating = true
      this.error = ''
      try {
        const body = new FormData()
        body.append('title', title)
        const response = await fetch(config.createUrl.replace('__skill__', this.skill), {
          method: 'POST',
          body,
          headers: { Accept: 'application/json', 'X-CSRFToken': csrfToken() },
          credentials: 'same-origin',
        })
        if (!response.ok) throw new Error(String(response.status))
        const folder = await response.json()
        this.options = [...this.options, folder]
        this.set(folder.id)
        this.close(true)
      } catch {
        this.error = "Papka yaratilmadi. Ruxsatingizni tekshiring yoki qayta urinib ko'ring."
      } finally {
        this.creating = false
      }
    },
  }))
})
