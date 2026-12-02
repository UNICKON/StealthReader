const wait = ms => new Promise(resolve => setTimeout(resolve, ms))

// 手指"点一下"的时候真机总带几像素抖动，累积到十几像素很常见。这个阈值以内的移动
// 一律当点击（叫/收底栏），超过才算划动。
const TAP_SLOP = 14

const debounce = (f, wait, immediate) => {
    let timeout
    return (...args) => {
        const later = () => {
            timeout = null
            if (!immediate) f(...args)
        }
        const callNow = immediate && !timeout
        if (timeout) clearTimeout(timeout)
        timeout = setTimeout(later, wait)
        if (callNow) f(...args)
    }
}

const lerp = (min, max, x) => x * (max - min) + min
const easeOutQuad = x => 1 - (1 - x) * (1 - x)
const animate = (a, b, duration, ease, render) => new Promise(resolve => {
    let start
    const step = now => {
        if (document.hidden) {
            render(lerp(a, b, 1))
            return resolve()
        }
        start ??= now
        const fraction = Math.min(1, (now - start) / duration)
        render(lerp(a, b, ease(fraction)))
        if (fraction < 1) requestAnimationFrame(step)
        else resolve()
    }
    if (document.hidden) {
        render(lerp(a, b, 1))
        return resolve()
    }
    requestAnimationFrame(step)
})

// collapsed range doesn't return client rects sometimes (or always?)
// try make get a non-collapsed range or element
const uncollapse = range => {
    if (!range?.collapsed) return range
    const { endOffset, endContainer } = range
    if (endContainer.nodeType === 1) {
        const node = endContainer.childNodes[endOffset]
        if (node?.nodeType === 1) return node
        return endContainer
    }
    if (endOffset + 1 < endContainer.length) range.setEnd(endContainer, endOffset + 1)
    else if (endOffset > 1) range.setStart(endContainer, endOffset - 1)
    else return endContainer.parentNode
    return range
}

const makeRange = (doc, node, start, end = start) => {
    const range = doc.createRange()
    range.setStart(node, start)
    range.setEnd(node, end)
    return range
}

// use binary search to find an offset value in a text node
const bisectNode = (doc, node, cb, start = 0, end = node.nodeValue.length) => {
    if (end - start === 1) {
        const result = cb(makeRange(doc, node, start), makeRange(doc, node, end))
        return result < 0 ? start : end
    }
    const mid = Math.floor(start + (end - start) / 2)
    const result = cb(makeRange(doc, node, start, mid), makeRange(doc, node, mid, end))
    return result < 0 ? bisectNode(doc, node, cb, start, mid)
        : result > 0 ? bisectNode(doc, node, cb, mid, end) : mid
}

const { SHOW_ELEMENT, SHOW_TEXT, SHOW_CDATA_SECTION,
    FILTER_ACCEPT, FILTER_REJECT, FILTER_SKIP } = NodeFilter

const filter = SHOW_ELEMENT | SHOW_TEXT | SHOW_CDATA_SECTION

// needed cause there seems to be a bug in `getBoundingClientRect()` in Firefox
// where it fails to include rects that have zero width and non-zero height
// (CSSOM spec says "rectangles [...] of which the height or width is not zero")
// which makes the visible range include an extra space at column boundaries
const getBoundingClientRect = target => {
    let top = Infinity, right = -Infinity, left = Infinity, bottom = -Infinity
    for (const rect of target.getClientRects()) {
        left = Math.min(left, rect.left)
        top = Math.min(top, rect.top)
        right = Math.max(right, rect.right)
        bottom = Math.max(bottom, rect.bottom)
    }
    return new DOMRect(left, top, right - left, bottom - top)
}

const getVisibleRange = (doc, start, end, mapRect) => {
    // first get all visible nodes
    const acceptNode = node => {
        const name = node.localName?.toLowerCase()
        // ignore all scripts, styles, and their children
        if (name === 'script' || name === 'style') return FILTER_REJECT
        if (node.nodeType === 1) {
            const { left, right } = mapRect(node.getBoundingClientRect())
            // no need to check child nodes if it's completely out of view
            if (right < start || left > end) return FILTER_REJECT
            // elements must be completely in view to be considered visible
            // because you can't specify offsets for elements
            if (left >= start && right <= end) return FILTER_ACCEPT
            // TODO: it should probably allow elements that do not contain text
            // because they can exceed the whole viewport in both directions
            // especially in scrolled mode
        } else {
            // ignore empty text nodes
            if (!node.nodeValue?.trim()) return FILTER_SKIP
            // create range to get rect
            const range = doc.createRange()
            range.selectNodeContents(node)
            const { left, right } = mapRect(range.getBoundingClientRect())
            // it's visible if any part of it is in view
            if (right >= start && left <= end) return FILTER_ACCEPT
        }
        return FILTER_SKIP
    }
    const walker = doc.createTreeWalker(doc.body, filter, { acceptNode })
    const nodes = []
    for (let node = walker.nextNode(); node; node = walker.nextNode())
        nodes.push(node)

    // we're only interested in the first and last visible nodes
    const from = nodes[0] ?? doc.body
    const to = nodes[nodes.length - 1] ?? from

    // find the offset at which visibility changes
    const startOffset = from.nodeType === 1 ? 0
        : bisectNode(doc, from, (a, b) => {
            const p = mapRect(getBoundingClientRect(a))
            const q = mapRect(getBoundingClientRect(b))
            if (p.right < start && q.left > start) return 0
            return q.left > start ? -1 : 1
        })
    const endOffset = to.nodeType === 1 ? 0
        : bisectNode(doc, to, (a, b) => {
            const p = mapRect(getBoundingClientRect(a))
            const q = mapRect(getBoundingClientRect(b))
            if (p.right < end && q.left > end) return 0
            return q.left > end ? -1 : 1
        })

    const range = doc.createRange()
    range.setStart(from, startOffset)
    range.setEnd(to, endOffset)
    return range
}

const selectionIsBackward = sel => {
    const range = document.createRange()
    range.setStart(sel.anchorNode, sel.anchorOffset)
    range.setEnd(sel.focusNode, sel.focusOffset)
    return range.collapsed
}

const setSelectionTo = (target, collapse) => {
    let range
    if (target.startContainer) range = target.cloneRange()
    else if (target.nodeType) {
        range = document.createRange()
        range.selectNode(target)
    }
    if (range) {
        const sel = range.startContainer.ownerDocument.defaultView.getSelection()
        if (sel) {
            sel.removeAllRanges()
            if (collapse === -1) range.collapse(true)
            else if (collapse === 1) range.collapse()
            sel.addRange(range)
        }
    }
}

const getDirection = doc => {
    const { defaultView } = doc
    const { writingMode, direction } = defaultView.getComputedStyle(doc.body)
    const vertical = writingMode === 'vertical-rl'
        || writingMode === 'vertical-lr'
    const rtl = doc.body.dir === 'rtl'
        || direction === 'rtl'
        || doc.documentElement.dir === 'rtl'
    return { vertical, rtl }
}

const getBackground = doc => {
    const bodyStyle = doc.defaultView.getComputedStyle(doc.body)
    return bodyStyle.backgroundColor === 'rgba(0, 0, 0, 0)'
        && bodyStyle.backgroundImage === 'none'
        ? doc.defaultView.getComputedStyle(doc.documentElement).background
        : bodyStyle.background
}

const makeMarginals = (length, part) => Array.from({ length }, () => {
    const div = document.createElement('div')
    const child = document.createElement('div')
    div.append(child)
    child.setAttribute('part', part)
    return div
})

const setStylesImportant = (el, styles) => {
    const { style } = el
    for (const [k, v] of Object.entries(styles)) style.setProperty(k, v, 'important')
}

class View {
    #destroyed = false
    #observer = new ResizeObserver(() => this.expand())
    #element = document.createElement('div')
    #iframe = document.createElement('iframe')
    #contentRange = document.createRange()
    #overlayer
    #vertical = false
    #rtl = false
    #column = true
    #size
    #layout = {}
    constructor({ container, onExpand }) {
        this.container = container
        this.onExpand = onExpand
        this.#iframe.setAttribute('part', 'filter')
        this.#element.append(this.#iframe)
        Object.assign(this.#element.style, {
            boxSizing: 'content-box',
            position: 'relative',
            overflow: 'hidden',
            flex: '0 0 auto',
            width: '100%', height: '100%',
            display: 'flex',
            justifyContent: 'center',
            alignItems: 'center',
        })
        Object.assign(this.#iframe.style, {
            overflow: 'hidden',
            border: '0',
            display: 'none',
            width: '100%', height: '100%',
        })
        // `allow-scripts` is needed for events because of WebKit bug
        // https://bugs.webkit.org/show_bug.cgi?id=218086
        this.#iframe.setAttribute('sandbox', 'allow-same-origin allow-scripts')
        this.#iframe.setAttribute('scrolling', 'no')
    }
    get element() {
        return this.#element
    }
    get document() {
        return this.#iframe.contentDocument
    }
    async load(src, afterLoad, beforeRender) {
        if (typeof src !== 'string') throw new Error(`${src} is not string`)
        return new Promise((resolve, reject) => {
            this.#iframe.addEventListener('load', () => {
                try {
                const doc = this.document
                afterLoad?.(doc)

                // it needs to be visible for Firefox to get computed style
                this.#iframe.style.display = 'block'
                const { vertical, rtl } = getDirection(doc)
                const background = getBackground(doc)
                this.#iframe.style.display = 'none'

                this.#vertical = vertical
                this.#rtl = rtl

                this.#contentRange.selectNodeContents(doc.body)
                const layout = beforeRender?.({ vertical, rtl, background })
                this.#iframe.style.display = 'block'
                this.render(layout)
                this.#observer.observe(doc.body)

                // the resize observer above doesn't work in Firefox
                // (see https://bugzilla.mozilla.org/show_bug.cgi?id=1832939)
                // until the bug is fixed we can at least account for font load
                doc.fonts.ready.then(() => this.expand())

                resolve()
                } catch (error) { reject(error) }
            }, { once: true })
            this.#iframe.src = src
        })
    }
    render(layout) {
        if (!layout) return
        this.#column = layout.flow !== 'scrolled'
        this.#layout = layout
        if (this.#column) this.columnize(layout)
        else this.scrolled(layout)
    }
    scrolled({ gap, columnWidth }) {
        const vertical = this.#vertical
        const doc = this.document
        setStylesImportant(doc.documentElement, {
            'box-sizing': 'border-box',
            'padding': vertical ? `${gap}px 0` : `0 ${gap}px`,
            'column-width': 'auto',
            'height': 'auto',
            'width': 'auto',
        })
        setStylesImportant(doc.body, {
            [vertical ? 'max-height' : 'max-width']: `${columnWidth}px`,
            'margin': 'auto',
        })
        this.setImageSize()
        this.expand()
    }
    columnize({ width, height, gap, columnWidth }) {
        const vertical = this.#vertical
        this.#size = vertical ? height : width

        const doc = this.document
        setStylesImportant(doc.documentElement, {
            'box-sizing': 'border-box',
            'column-width': `${Math.trunc(columnWidth)}px`,
            'column-gap': `${gap}px`,
            'column-fill': 'auto',
            ...(vertical
                ? { 'width': `${width}px` }
                : { 'height': `${height}px` }),
            'padding': vertical ? `${gap / 2}px 0` : `0 ${gap / 2}px`,
            'overflow': 'hidden',
            // force wrap long words
            'overflow-wrap': 'break-word',
            // reset some potentially problematic props
            'position': 'static', 'border': '0', 'margin': '0',
            'max-height': 'none', 'max-width': 'none',
            'min-height': 'none', 'min-width': 'none',
            // fix glyph clipping in WebKit
            '-webkit-line-box-contain': 'block glyphs replaced',
        })
        setStylesImportant(doc.body, {
            'max-height': 'none',
            'max-width': 'none',
            'margin': '0',
        })
        this.setImageSize()
        this.expand()
    }
    setImageSize() {
        const { width, height, margin } = this.#layout
        const vertical = this.#vertical
        const doc = this.document
        for (const el of doc.body.querySelectorAll('img, svg, video')) {
            // preserve max size if they are already set
            const { maxHeight, maxWidth } = doc.defaultView.getComputedStyle(el)
            setStylesImportant(el, {
                'max-height': vertical
                    ? (maxHeight !== 'none' && maxHeight !== '0px' ? maxHeight : '100%')
                    : `${height - margin * 2}px`,
                'max-width': vertical
                    ? `${width - margin * 2}px`
                    : (maxWidth !== 'none' && maxWidth !== '0px' ? maxWidth : '100%'),
                'object-fit': 'contain',
                'page-break-inside': 'avoid',
                'break-inside': 'avoid',
                'box-sizing': 'border-box',
            })
        }
    }
    expand() {
        if (this.#destroyed || !this.document?.documentElement) return
        const { documentElement } = this.document
        if (this.#column) {
            const side = this.#vertical ? 'height' : 'width'
            const otherSide = this.#vertical ? 'width' : 'height'
            const contentRect = this.#contentRange.getBoundingClientRect()
            const rootRect = documentElement.getBoundingClientRect()
            // offset caused by column break at the start of the page
            // which seem to be supported only by WebKit and only for horizontal writing
            const contentStart = this.#vertical ? 0
                : this.#rtl ? rootRect.right - contentRect.right : contentRect.left - rootRect.left
            const contentSize = contentStart + contentRect[side]
            const pageCount = Math.ceil(contentSize / this.#size)
            const expandedSize = pageCount * this.#size
            this.#element.style.padding = '0'
            this.#iframe.style[side] = `${expandedSize}px`
            this.#element.style[side] = `${expandedSize + this.#size * 2}px`
            this.#iframe.style[otherSide] = '100%'
            this.#element.style[otherSide] = '100%'
            documentElement.style[side] = `${this.#size}px`
            if (this.#overlayer) {
                this.#overlayer.element.style.margin = '0'
                this.#overlayer.element.style.left = this.#vertical ? '0' : `${this.#size}px`
                this.#overlayer.element.style.top = this.#vertical ? `${this.#size}px` : '0'
                this.#overlayer.element.style[side] = `${expandedSize}px`
                this.#overlayer.redraw()
            }
        } else {
            const side = this.#vertical ? 'width' : 'height'
            const otherSide = this.#vertical ? 'height' : 'width'
            const contentSize = documentElement.getBoundingClientRect()[side]
            const expandedSize = contentSize
            const { margin } = this.#layout
            const padding = this.#vertical ? `0 ${margin}px` : `${margin}px 0`
            this.#element.style.padding = padding
            this.#iframe.style[side] = `${expandedSize}px`
            this.#element.style[side] = `${expandedSize}px`
            this.#iframe.style[otherSide] = '100%'
            this.#element.style[otherSide] = '100%'
            if (this.#overlayer) {
                this.#overlayer.element.style.margin = padding
                this.#overlayer.element.style.left = '0'
                this.#overlayer.element.style.top = '0'
                this.#overlayer.element.style[side] = `${expandedSize}px`
                this.#overlayer.redraw()
            }
        }
        this.onExpand()
    }
    set overlayer(overlayer) {
        this.#overlayer = overlayer
        this.#element.append(overlayer.element)
    }
    get overlayer() {
        return this.#overlayer
    }
    destroy() {
        this.#destroyed = true
        this.#observer.disconnect()
    }
}

// NOTE: everything here assumes the so-called "negative scroll type" for RTL
export class Paginator extends HTMLElement {
    static observedAttributes = [
        'flow', 'gap', 'margin',
        'max-inline-size', 'max-block-size', 'max-column-count',
    ]
    #root = this.attachShadow({ mode: 'closed' })
    #observer = new ResizeObserver(() => this.render())
    #top
    #background
    #container
    #header
    #footer
    #view
    // StealthReader: keep the active chapter and its neighbors in one scroll surface.
    #views = new Map()
    #loading = new Map()
    #epoch = 0
    #layoutOffset = 0
    #vertical = false
    #rtl = false
    #margin = 0
    #index = -1
    #anchor = 0 // anchor view to a fraction (0-1), Range, or Element
    #justAnchored = false
    #locked = false // while true, prevent any further navigation
    #styles
    #styleMap = new WeakMap()
    #mediaQuery = matchMedia('(prefers-color-scheme: dark)')
    #mediaQueryListener
    #scrollBounds
    #touchState
    #touchScrolled
    #lastSectionTurn = 0
    #lastOffset = 0
    #lastVisibleRange
    constructor() {
        super()
        this.#root.innerHTML = `<style>
        :host {
            display: block;
            container-type: size;
        }
        :host, #top {
            box-sizing: border-box;
            position: relative;
            overflow: hidden;
            width: 100%;
            height: 100%;
        }
        #top {
            --_gap: 7%;
            --_margin: 48px;
            --_max-inline-size: 720px;
            --_max-block-size: 1440px;
            --_max-column-count: 2;
            --_max-column-count-portrait: 1;
            --_max-column-count-spread: var(--_max-column-count);
            --_half-gap: calc(var(--_gap) / 2);
            --_max-width: calc(var(--_max-inline-size) * var(--_max-column-count-spread));
            --_max-height: var(--_max-block-size);
            display: grid;
            grid-template-columns:
                minmax(var(--_half-gap), 1fr)
                var(--_half-gap)
                minmax(0, calc(var(--_max-width) - var(--_gap)))
                var(--_half-gap)
                minmax(var(--_half-gap), 1fr);
            grid-template-rows:
                minmax(var(--_margin), 1fr)
                minmax(0, var(--_max-height))
                minmax(var(--_margin), 1fr);
            &.vertical {
                --_max-column-count-spread: var(--_max-column-count-portrait);
                --_max-width: var(--_max-block-size);
                --_max-height: calc(var(--_max-inline-size) * var(--_max-column-count-spread));
            }
            @container (orientation: portrait) {
                & {
                    --_max-column-count-spread: var(--_max-column-count-portrait);
                }
                &.vertical {
                    --_max-column-count-spread: var(--_max-column-count);
                }
            }
        }
        #background {
            grid-column: 1 / -1;
            grid-row: 1 / -1;
        }
        #container {
            position: relative;
            grid-column: 2 / 5;
            grid-row: 2;
            overflow: hidden;
        }
        :host([flow="scrolled"]) #container {
            grid-column: 1 / -1;
            grid-row: 1 / -1;
            overflow: auto;
            scrollbar-width: none;
            overflow-anchor: none;
        }
        #container::-webkit-scrollbar { display: none; width: 0; height: 0; }
        #header {
            grid-column: 3 / 4;
            grid-row: 1;
        }
        #footer {
            grid-column: 3 / 4;
            grid-row: 3;
            align-self: end;
        }
        #header, #footer {
            display: grid;
            height: var(--_margin);
        }
        :is(#header, #footer) > * {
            display: flex;
            align-items: center;
            min-width: 0;
        }
        :is(#header, #footer) > * > * {
            width: 100%;
            overflow: hidden;
            white-space: nowrap;
            text-overflow: ellipsis;
            text-align: center;
            font-size: .75em;
            opacity: .6;
        }
        </style>
        <div id="top">
            <div id="background" part="filter"></div>
            <div id="header"></div>
            <div id="container"></div>
            <div id="footer"></div>
        </div>
        `

        this.#top = this.#root.getElementById('top')
        this.#background = this.#root.getElementById('background')
        this.#container = this.#root.getElementById('container')
        this.#header = this.#root.getElementById('header')
        this.#footer = this.#root.getElementById('footer')

        this.#observer.observe(this.#container)
        // 本地补丁（StealthReader）：记下最后一次真实滚动位置。内容撑开（#expand 改内层尺寸）时
        // 浏览器会把滚动位置夹回去，撑开之后要拿它把位置放回来，否则翻过去的一页会被弹回上一页。
        this.#container.addEventListener('scroll', () => {
            this.#selectScrolledView()
            this.#lastOffset = this.start
            this.#layoutOffset = this.#viewOffset()
            this.dispatchEvent(new Event('scroll'))
        })
        this.#container.addEventListener('scroll', debounce(() => {
            if (this.scrolled) {
                if (this.#justAnchored) this.#justAnchored = false
                else this.#afterScroll('scroll')
            }
        }, 250))

        const opts = { passive: false }
        this.addEventListener('touchstart', this.#onTouchStart.bind(this), opts)
        this.addEventListener('touchmove', this.#onTouchMove.bind(this), opts)
        this.addEventListener('touchend', this.#onTouchEnd.bind(this))
        this.addEventListener('load', ({ detail: { doc } }) => {
            doc.addEventListener('touchstart', this.#onTouchStart.bind(this), opts)
            doc.addEventListener('touchmove', this.#onTouchMove.bind(this), opts)
            doc.addEventListener('touchend', this.#onTouchEnd.bind(this))
        })

        this.addEventListener('relocate', ({ detail }) => {
            if (detail.reason === 'selection') setSelectionTo(this.#anchor, 0)
            else if (detail.reason === 'navigation') {
                if (this.#anchor === 1) setSelectionTo(detail.range, 1)
                else if (typeof this.#anchor === 'number')
                    setSelectionTo(detail.range, -1)
                else setSelectionTo(this.#anchor, -1)
            }
        })
        const checkPointerSelection = debounce((range, sel) => {
            if (!sel.rangeCount) return
            const selRange = sel.getRangeAt(0)
            const backward = selectionIsBackward(sel)
            if (backward && selRange.compareBoundaryPoints(Range.START_TO_START, range) < 0)
                this.prev()
            else if (!backward && selRange.compareBoundaryPoints(Range.END_TO_END, range) > 0)
                this.next()
        }, 700)
        this.addEventListener('load', ({ detail: { doc } }) => {
            let isPointerSelecting = false
            doc.addEventListener('pointerdown', () => isPointerSelecting = true)
            doc.addEventListener('pointerup', () => isPointerSelecting = false)
            let isKeyboardSelecting = false
            doc.addEventListener('keydown', () => isKeyboardSelecting = true)
            doc.addEventListener('keyup', () => isKeyboardSelecting = false)
            doc.addEventListener('selectionchange', () => {
                if (this.scrolled) return
                const range = this.#lastVisibleRange
                if (!range) return
                const sel = doc.getSelection()
                if (!sel.rangeCount) return
                if (isPointerSelecting && sel.type === 'Range')
                    checkPointerSelection(range, sel)
                else if (isKeyboardSelecting) {
                    const selRange = sel.getRangeAt(0).cloneRange()
                    const backward = selectionIsBackward(sel)
                    if (!backward) selRange.collapse()
                    this.#scrollToAnchor(selRange)
                }
            })
            doc.addEventListener('focusin', e => this.scrolled ? null :
                // NOTE: `requestAnimationFrame` is needed in WebKit
                requestAnimationFrame(() => this.#scrollToAnchor(e.target)))
        })

        this.#mediaQueryListener = () => {
            if (!this.#view) return
            this.#background.style.background = getBackground(this.#view.document)
        }
        this.#mediaQuery.addEventListener('change', this.#mediaQueryListener)
    }
    attributeChangedCallback(name, _, value) {
        switch (name) {
            case 'flow':
                this.#epoch++
                this.#loading.clear()
                this.#pruneViews(true)
                this.render()
                this.#fillNeighbors()
                break
            case 'gap':
            case 'margin':
            case 'max-block-size':
            case 'max-column-count':
                this.#top.style.setProperty('--_' + name, value)
                break
            case 'max-inline-size':
                // needs explicit `render()` as it doesn't necessarily resize
                this.#top.style.setProperty('--_' + name, value)
                this.render()
                break
        }
    }
    open(book) {
        this.bookDir = book.dir
        this.sections = book.sections
        book.transformTarget?.addEventListener('data', ({ detail }) => {
            if (detail.type !== 'text/css') return
            const w = innerWidth
            const h = innerHeight
            detail.data = Promise.resolve(detail.data).then(data => data
                // unprefix as most of the props are (only) supported unprefixed
                .replace(/(?<=[{\s;])-epub-/gi, '')
                // replace vw and vh as they cause problems with layout
                .replace(/(\d*\.?\d+)vw/gi, (_, d) => parseFloat(d) * w / 100 + 'px')
                .replace(/(\d*\.?\d+)vh/gi, (_, d) => parseFloat(d) * h / 100 + 'px')
                // `page-break-*` unsupported in columns; replace with `column-break-*`
                .replace(/page-break-(after|before|inside)\s*:/gi, (_, x) =>
                    `-webkit-column-break-${x}:`)
                .replace(/break-(after|before|inside)\s*:\s*(avoid-)?page/gi, (_, x, y) =>
                    `break-${x}: ${y ?? ''}column`))
        })
    }
    #createView() {
        this.#epoch++
        this.#loading.clear()
        for (const [index, view] of this.#views) {
            if (view === this.#view) continue
            view.destroy()
            view.element.remove()
            this.sections[index]?.unload?.()
        }
        this.#views.clear()
        if (this.#view) {
            this.#view.destroy()
            this.#container.removeChild(this.#view.element)
        }
        this.#view = new View({
            container: this,
            // 本地补丁（StealthReader）：内容撑开时把滚动位置放回刚看的那一页。
            // 上游是拿 #anchor 重新定位，而 #anchor 常常还停在上一页的范围，
            // 于是刚翻过去的一页会被弹回来（手机上的手感就是翻页乱跳）。
            onExpand: () => {
                if (this.continuous) { this.#preserveScrolledLayout(); return }
                const want = this.#lastOffset
                if (!Number.isFinite(want) || Math.abs(this.start - want) <= 2) return
                try { this.#scrollTo(want, 'page') } catch (e) { /* 还没有 view */ }
            },
        })
        this.#container.append(this.#view.element)
        this.#view.element.dataset.sectionIndex = this.#index
        this.#views.set(this.#index, this.#view)
        return this.#view
    }
    get continuous() { return this.scrolled && !this.#vertical }
    #viewOffset(view = this.#view) {
        return this.continuous && view ? view.element.offsetTop : 0
    }
    #restoreScrolledOffset() {
        if (!this.#view || !this.continuous) return
        const top = this.#viewOffset() + Math.max(0, this.#lastOffset)
        if (Math.abs(this.#container.scrollTop - top) > 1) this.#container.scrollTop = top
        this.#layoutOffset = this.#viewOffset()
    }
    #preserveScrolledLayout() {
        if (!this.#view || !this.continuous) return
        // Appending/resizing a chapter below the viewport must not rewind a live gesture.
        const offset = this.#viewOffset()
        const delta = offset - this.#layoutOffset
        if (delta) this.#container.scrollTop += delta
        this.#layoutOffset = offset
        this.#lastOffset = this.start
    }
    #selectScrolledView() {
        if (!this.continuous || !this.#view) return
        const top = this.#container.scrollTop + this.#margin + 1
        let active = null
        for (const [index, view] of this.#views) {
            if (view.element.offsetTop <= top && (!active || index > active[0])) active = [index, view]
        }
        if (!active || active[0] === this.#index) return
        ;[this.#index, this.#view] = active
        this.#lastOffset = this.start
        this.#layoutOffset = this.#viewOffset()
        this.#afterScroll('scroll')
        this.#fillNeighbors()
    }
    #pruneViews(all = false) {
        const keep = new Set([this.#index, this.#adjacentIndex(-1), this.#adjacentIndex(1)])
        const top = this.#container.scrollTop
        const offset = this.start
        let removed = false
        for (const [index, view] of this.#views) {
            const begin = view.element.offsetTop
            const end = begin + view.element.getBoundingClientRect().height
            const nearViewport = end >= top - this.size && begin <= top + this.size * 2
            if (view === this.#view || (!all && (keep.has(index) || nearViewport))) continue
            view.destroy()
            view.element.remove()
            this.#views.delete(index)
            this.sections[index]?.unload?.()
            removed = true
        }
        if (!removed) return
        this.#lastOffset = offset
        this.#restoreScrolledOffset()
    }
    #fillNeighbors() {
        if (!this.continuous || !this.#view) return
        this.#pruneViews()
        for (const index of this.#neighborCandidates()) {
            if (index == null || this.#views.has(index) || this.#loading.has(index)) continue
            const epoch = this.#epoch
            const loading = this.#loadNeighbor(index, epoch)
                .catch(error => console.warn('Chapter prefetch failed', index, error))
                .finally(() => { if (this.#loading.get(index) === loading) this.#loading.delete(index) })
            this.#loading.set(index, loading)
        }
    }
    #neighborCandidates() {
        if (!this.continuous || !this.#views.size || this.#views.size >= 64) return []
        const ordered = [...this.#views].sort(([a], [b]) => a - b)
        const [firstIndex, first] = ordered[0], [lastIndex, last] = ordered.at(-1)
        const top = this.#container.scrollTop
        const bottom = last.element.offsetTop + last.element.getBoundingClientRect().height
        // Short sections can require several chapters to fill a viewport. One neighbor is
        // sufficient for a long chapter; otherwise extend to one viewport past each edge.
        const before = top - first.element.offsetTop < this.size
            || !this.#views.has(this.#adjacentIndex(-1))
        const after = bottom < top + this.size * 2
            || !this.#views.has(this.#adjacentIndex(1))
        return [before ? this.#adjacentIndex(-1, firstIndex) : null,
            after ? this.#adjacentIndex(1, lastIndex) : null]
    }
    async #loadNeighbor(index, epoch) {
        const src = await this.sections[index].load()
        if (epoch !== this.#epoch || !this.continuous) return
        const view = new View({ container: this, onExpand: () => {
            if (this.#views.get(index) === view) this.#preserveScrolledLayout()
        } })
        // Render offscreen first: inserting a half-sized iframe above the reader would jump.
        Object.assign(view.element.style, { position: 'absolute', visibility: 'hidden', top: '0' })
        view.element.dataset.sectionIndex = index
        const next = [...this.#container.children].find(el => Number(el.dataset.sectionIndex) > index)
        // Moving an already loaded iframe reloads it in Safari and drops all event handlers.
        this.#container.insertBefore(view.element, next ?? null)
        try {
            await view.load(src, doc => {
                const before = doc.createElement('style'), after = doc.createElement('style')
                doc.head.prepend(before)
                doc.head.append(after)
                this.#styleMap.set(doc, [before, after])
                this.#applyDocumentStyles(doc)
                this.dispatchEvent(new CustomEvent('load', { detail: { doc, index } }))
            }, info => {
                if (info.vertical) throw new Error('Vertical chapter uses individual navigation')
                return this.#beforeRender(info)
            })
            if (epoch !== this.#epoch || !this.continuous ||
                !this.#neighborCandidates().includes(index)) {
                view.destroy(); view.element.remove(); return
            }
            const offset = this.start
            Object.assign(view.element.style, { position: 'relative', visibility: '', top: '' })
            this.#views.set(index, view)
            this.#lastOffset = offset
            this.#restoreScrolledOffset()
            this.dispatchEvent(new CustomEvent('create-overlayer', { detail: {
                doc: view.document, index, attach: overlayer => view.overlayer = overlayer,
            } }))
            this.#fillNeighbors()
        } catch (error) { view.destroy(); view.element.remove(); throw error }
    }
    scrollContinuous(distance) {
        if (!this.continuous) return false
        const before = this.#container.scrollTop
        this.#container.scrollTop += distance
        const moved = Math.abs(before - this.#container.scrollTop) > 0.5
        this.#selectScrolledView()
        this.#lastOffset = this.start
        return moved
    }
    #beforeRender({ vertical, rtl, background }) {
        this.#vertical = vertical
        this.#rtl = rtl
        this.#top.classList.toggle('vertical', vertical)

        // set background to `doc` background
        // this is needed because the iframe does not fill the whole element
        this.#background.style.background = background

        const { width, height } = this.#container.getBoundingClientRect()
        const size = vertical ? height : width

        const style = getComputedStyle(this.#top)
        const maxInlineSize = parseFloat(style.getPropertyValue('--_max-inline-size'))
        const maxColumnCount = parseInt(style.getPropertyValue('--_max-column-count-spread'))
        const margin = parseFloat(style.getPropertyValue('--_margin'))
        this.#margin = margin

        const g = parseFloat(style.getPropertyValue('--_gap')) / 100
        // The gap will be a percentage of the #container, not the whole view.
        // This means the outer padding will be bigger than the column gap. Let
        // `a` be the gap percentage. The actual percentage for the column gap
        // will be (1 - a) * a. Let us call this `b`.
        //
        // To make them the same, we start by shrinking the outer padding
        // setting to `b`, but keep the column gap setting the same at `a`. Then
        // the actual size for the column gap will be (1 - b) * a. Repeating the
        // process again and again, we get the sequence
        //     x₁ = (1 - b) * a
        //     x₂ = (1 - x₁) * a
        //     ...
        // which converges to x = (1 - x) * a. Solving for x, x = a / (1 + a).
        // So to make the spacing even, we must shrink the outer padding with
        //     f(x) = x / (1 + x).
        // But we want to keep the outer padding, and make the inner gap bigger.
        // So we apply the inverse, f⁻¹ = -x / (x - 1) to the column gap.
        const gap = -g / (g - 1) * size

        const flow = this.getAttribute('flow')
        if (flow === 'scrolled') {
            // FIXME: vertical-rl only, not -lr
            this.setAttribute('dir', vertical ? 'rtl' : 'ltr')
            this.#top.style.padding = '0'
            const columnWidth = maxInlineSize

            this.heads = null
            this.feet = null
            this.#header.replaceChildren()
            this.#footer.replaceChildren()

            this.#margin = this.continuous ? 0 : margin
            return { flow, margin: this.#margin, gap, columnWidth }
        }

        const divisor = Math.min(maxColumnCount, Math.ceil(size / maxInlineSize))
        const columnWidth = (size / divisor) - gap
        this.setAttribute('dir', rtl ? 'rtl' : 'ltr')

        const marginalDivisor = vertical
            ? Math.min(2, Math.ceil(width / maxInlineSize))
            : divisor
        const marginalStyle = {
            gridTemplateColumns: `repeat(${marginalDivisor}, 1fr)`,
            gap: `${gap}px`,
            direction: this.bookDir === 'rtl' ? 'rtl' : 'ltr',
        }
        Object.assign(this.#header.style, marginalStyle)
        Object.assign(this.#footer.style, marginalStyle)
        const heads = makeMarginals(marginalDivisor, 'head')
        const feet = makeMarginals(marginalDivisor, 'foot')
        this.heads = heads.map(el => el.children[0])
        this.feet = feet.map(el => el.children[0])
        this.#header.replaceChildren(...heads)
        this.#footer.replaceChildren(...feet)

        return { height, width, margin, gap, columnWidth }
    }
    render() {
        if (!this.#view) return
        if (this.continuous) {
            this.#selectScrolledView()
            const owner = this.#anchor?.startContainer?.ownerDocument ?? this.#anchor?.ownerDocument
            if (owner && owner !== this.#view.document) this.#anchor = this.#getVisibleRange()
        }
        this.#view.render(this.#beforeRender({
            vertical: this.#vertical,
            rtl: this.#rtl,
        }))
        this.#scrollToAnchor(this.#anchor)
        if (this.continuous) {
            for (const view of this.#views.values()) if (view !== this.#view)
                view.render(this.#beforeRender({ vertical: false, rtl: this.#rtl }))
            this.#fillNeighbors()
        }
    }
    get scrolled() {
        return this.getAttribute('flow') === 'scrolled'
    }
    get scrollProp() {
        const { scrolled } = this
        return this.#vertical ? (scrolled ? 'scrollLeft' : 'scrollTop')
            : scrolled ? 'scrollTop' : 'scrollLeft'
    }
    get sideProp() {
        const { scrolled } = this
        return this.#vertical ? (scrolled ? 'width' : 'height')
            : scrolled ? 'height' : 'width'
    }
    get size() {
        return this.#container.getBoundingClientRect()[this.sideProp]
    }
    get viewSize() {
        return this.#view.element.getBoundingClientRect()[this.sideProp]
    }
    get start() {
        return Math.max(0, Math.abs(this.#container[this.scrollProp]) - this.#viewOffset())
    }
    get end() {
        return this.start + this.size
    }
    get page() {
        return Math.floor(((this.start + this.end) / 2) / this.size)
    }
    get pages() {
        return Math.round(this.viewSize / this.size)
    }
    scrollBy(dx, dy) {
        const delta = this.#vertical ? dy : dx
        const element = this.#container
        const { scrollProp } = this
        const [offset, a, b] = this.#scrollBounds
        const rtl = this.#rtl
        const min = rtl ? offset - b : offset - a
        const max = rtl ? offset + a : offset + b
        element[scrollProp] = Math.max(min, Math.min(max,
            element[scrollProp] + delta))
    }
    snap(vx, vy) {
        if (this.continuous) return
        // 本地补丁（StealthReader）：分页模式下 #scrollBounds 从来不会被赋值，
        // 而 #onTouchEnd 在手机上每次点一下都会调到这里 → 解构 undefined 抛 TypeError。
        // 分页模式本来就没有"滚到哪一页附近"这回事，直接返回。
        if (!this.scrolled) return
        const velocity = this.#vertical ? vy : vx
        const [offset, a, b] = this.#scrollBounds
        const { start, end, pages, size } = this
        const min = Math.abs(offset) - a
        const max = Math.abs(offset) + b
        const d = velocity * (this.#rtl ? -size : size)
        const page = Math.floor(
            Math.max(min, Math.min(max, (start + end) / 2
                + (isNaN(d) ? 0 : d))) / size)

        this.#scrollToPage(page, 'snap').then(() => {
            const dir = page <= 0 ? -1 : page >= pages - 1 ? 1 : null
            if (dir) return this.#goTo({
                index: this.#adjacentIndex(dir),
                anchor: dir < 0 ? () => 1 : () => 0,
            })
        })
    }
    // 本地补丁（StealthReader）——手机上的翻页触控改成"成熟阅读器"那套：
    //   · 点左侧 3 成往回、点右侧 3 成往前、点中间叫/收底栏（事件抛给外面，由 app.js 决定）；
    //   · 横着划（超过 24px 且明显比竖向长）翻一页，不再让正文跟着手指停在两页之间；
    //   · 竖着划、双指、捏过放大的、点链接的，一律不翻页；
    //   · 滚动模式仍然交给浏览器原生滚动，只在滚到头还想往下看时续下一章。
    #touchOf(e) {
        return (e.changedTouches && e.changedTouches[0])
            || (e.touches && e.touches[0]) || null
    }
    #onTouchStart(e) {
        const touch = this.#touchOf(e)
        const target = e.target
        this.#touchState = {
            x: touch?.screenX, y: touch?.screenY,
            cx: touch?.clientX, cy: touch?.clientY,
            t: e.timeStamp,
            vx: 0, vy: 0,
            dx: 0, dy: 0,
            moved: false,
            pinched: false,
            multitouch: false,
            link: !!(target && target.closest && target.closest('a[href]')),
        }
    }
    #onTouchMove(e) {
        const state = this.#touchState
        if (!state) return
        if (state.pinched) return
        state.pinched = globalThis.visualViewport?.scale > 1
        if (state.pinched) return
        if (e.touches.length > 1) {
            state.multitouch = true
            if (this.#touchScrolled) e.preventDefault()
            return
        }
        const touch = this.#touchOf(e)
        if (!touch) return
        const x = touch.screenX, y = touch.screenY
        const dx = (state.x ?? x) - x, dy = (state.y ?? y) - y
        state.x = x
        state.y = y
        state.dx += dx
        state.dy += dy
        if (Math.abs(state.dx) > 10 || Math.abs(state.dy) > 10) state.moved = true
        if (this.scrolled) return          // 滚动模式：竖向交给浏览器原生滚，别吃事件
        // 只横着划才吃事件：竖向留给人滚动/系统手势，别把整屏拖成橡皮筋
        if (!state.moved) return
        if (Math.abs(state.dx) > Math.abs(state.dy)) {
            this.#touchScrolled = true
            e.preventDefault()
        }
    }
    #onTouchEnd() {
        this.#touchScrolled = false
        const state = this.#touchState
        this.#touchState = null
        if (!state) return
        if (this.scrolled) return this.#turnAtSectionEdge(state)
        if (state.pinched || state.multitouch || state.link) return
        const { dx, dy } = state
        // 以前只有"一个 move 事件都没有"才算点击（moved 在累积超过 10px 时就置位），
        // 于是真机上抖了十来像素的一下点击既不翻页也不叫底栏——屏幕上像死了。
        // 现在按位移判：抖动范围内一律当点击。
        if (Math.abs(dx) < TAP_SLOP && Math.abs(dy) < TAP_SLOP)
            return this.#tapAt(state.cx, state.cy)
        if (Math.abs(dx) < 24 || Math.abs(dx) < Math.abs(dy) * 1.2) return
        this.#touchTurn(dx > 0 ? 1 : -1)     // 手指往左 = 看下一页
    }
    /** 点一下：左右三分之一翻页，中间那一竖条抛给外面（叫底栏）。
     *  按屏幕宽度算，不用宿主元素的盒子——分页时整卷内容是横向排开的，
     *  那个盒子会跟着整卷宽度涨到几千像素（真机触摸给的 clientX 是干净的，
     *  走 CDP 灌事件时会带上这卷的偏移，所以只做兜底夹取）。 */
    /** 点一下：左右三分之一翻页，中间那一竖条抛给外面（叫底栏）。
     *  报上来的 clientX 有两种口径：有的环境给屏幕坐标（0..屏宽），有的是"整卷坐标"
     *  ——分页时整卷内容是横向排开的，能到几千。两种口径按页宽取模都能折回当前这一页：
     *  屏幕坐标下 start 是页宽的整数倍，取模等于没动。 */
    #tapAt(cx, cy, turn = true) {
        const w = globalThis.innerWidth || this.viewSize || 1
        const raw = Number(cx)
        const step = Number(this.size) > 1 ? Number(this.size) : w
        const start = Number(this.start) || 0
        let x = Number.isFinite(raw) ? raw : step / 2
        if (turn) x = (((x - start) % step) + step) % step
        const span = turn ? step : w
        x = Math.max(0, Math.min(span, x))
        const zone = !turn ? 'middle'
            : x < span * 0.3 ? 'prev' : x > span * 0.7 ? 'next' : 'middle'
        // 竖着的坐标同样只报"在这一页的第几成"，不报原始 clientY：
        // 有的环境给的 clientY 也带偏移（滚动模式里会是整篇文档的坐标），
        // 换算成比例之后，外面判"点在不在最下面那一条"就不会被偏移带跑。
        const doc = this.#view && this.#view.document
        const docH = doc ? (doc.documentElement.clientHeight || 0) : 0
        const yf = docH > 0 ? (Number(cy) || 0) / docH : null
        this.dispatchEvent(new CustomEvent('tap', {
            detail: { zone, x, y: Number(cy) || 0, clientY: Number(cy) || 0, raw, yf },
            bubbles: true, composed: true,
        }))
        if (!turn) return                    // 滚动模式里没有"点左三分之一翻页"这回事
        if (zone === 'prev') this.#touchTurn(-1)
        else if (zone === 'next') this.#touchTurn(1)
    }
    #touchTurn(dir) {
        this.dispatchEvent(new CustomEvent('swiped', {
            detail: { dir }, bubbles: true, composed: true,
        }))
        if (dir > 0) this.next()
        else this.prev()
    }
    /** 滚动模式：已经滚到头，手指还往上推（或者已经贴顶还往下拉）→ 接上下一章/上一章。
     *  foliate 自己不会这么干，而手指在 iframe 里滑是浏览器原生滚动，
     *  滚到边界之后不会再有 scroll 事件，所以只能在这里看手势。 */
    #turnAtSectionEdge(state) {
        if (!this.#view) return
        if (state.pinched || state.multitouch) return
        const { dx, dy } = state
        // 滚动模式里点一下（没划）：以前这条分支直接 return，正文上点哪儿都没反应，
        // 只有最底下那一条能叫出底栏。现在把点击照常抛上去，由外面决定叫/收。
        if (!state.link && Math.abs(dx) < TAP_SLOP && Math.abs(dy) < TAP_SLOP)
            return this.#tapAt(state.cx, state.cy, false)
        if (this.continuous) { this.#fillNeighbors(); return }
        if (Math.abs(dy) < 30 || Math.abs(dy) < Math.abs(dx) * 1.2) return
        const now = performance.now()
        if (now - this.#lastSectionTurn < 900) return
        // 正文既可能由 #container 滚，也可能由 iframe 自己的 document 滚，两头都认
        const doc = this.#view.document?.documentElement
        const innerAtBottom = doc ? doc.scrollTop + doc.clientHeight >= doc.scrollHeight - 4 : true
        const innerAtTop = doc ? doc.scrollTop <= 0 : true
        const atBottom = (this.viewSize - this.end <= 4) && innerAtBottom
        const atTop = this.start <= 0 && innerAtTop
        if (dy > 0 && atBottom) {
            this.#lastSectionTurn = now
            this.#touchTurn(1)
        } else if (dy < 0 && atTop) {
            this.#lastSectionTurn = now
            this.#touchTurn(-1)
        }
    }
    // allows one to process rects as if they were LTR and horizontal
    #getRectMapper() {
        if (this.scrolled) {
            const size = this.viewSize
            const margin = this.#margin
            return this.#vertical
                ? ({ left, right }) =>
                    ({ left: size - right - margin, right: size - left - margin })
                : ({ top, bottom }) => ({ left: top + margin, right: bottom + margin })
        }
        const pxSize = this.pages * this.size
        return this.#rtl
            ? ({ left, right }) =>
                ({ left: pxSize - right, right: pxSize - left })
            : this.#vertical
                ? ({ top, bottom }) => ({ left: top, right: bottom })
                : f => f
    }
    async #scrollToRect(rect, reason) {
        if (this.scrolled) {
            const offset = this.#getRectMapper()(rect).left - this.#margin
            return this.#scrollTo(offset, reason)
        }
        const offset = this.#getRectMapper()(rect).left
        return this.#scrollToPage(Math.floor(offset / this.size) + (this.#rtl ? -1 : 1), reason)
    }
    async #scrollTo(offset, reason, smooth) {
        this.#layoutOffset = this.#viewOffset()
        offset += this.#viewOffset()
        const element = this.#container
        const { scrollProp, size } = this
        if (element[scrollProp] === offset) {
            this.#scrollBounds = [offset, this.atStart ? 0 : size, this.atEnd ? 0 : size]
            this.#afterScroll(reason)
            return
        }
        // FIXME: vertical-rl only, not -lr
        if (this.scrolled && this.#vertical) offset = -offset
        if ((reason === 'snap' || smooth) && this.hasAttribute('animated')) return animate(
            element[scrollProp], offset, 300, easeOutQuad,
            x => element[scrollProp] = x,
        ).then(() => {
            this.#scrollBounds = [offset, this.atStart ? 0 : size, this.atEnd ? 0 : size]
            this.#afterScroll(reason)
        })
        else {
            element[scrollProp] = offset
            this.#scrollBounds = [offset, this.atStart ? 0 : size, this.atEnd ? 0 : size]
            this.#afterScroll(reason)
        }
    }
    async #scrollToPage(page, reason, smooth) {
        const offset = this.size * (this.#rtl ? -page : page)
        return this.#scrollTo(offset, reason, smooth)
    }
    async scrollToAnchor(anchor, select) {
        return this.#scrollToAnchor(anchor, select ? 'selection' : 'navigation')
    }
    async #scrollToAnchor(anchor, reason = 'anchor') {
        this.#anchor = anchor
        const rects = uncollapse(anchor)?.getClientRects?.()
        // if anchor is an element or a range
        if (rects) {
            // when the start of the range is immediately after a hyphen in the
            // previous column, there is an extra zero width rect in that column
            const rect = Array.from(rects)
                .find(r => r.width > 0 && r.height > 0) || rects[0]
            if (!rect) return
            await this.#scrollToRect(rect, reason)
            return
        }
        // if anchor is a fraction
        if (this.scrolled) {
            await this.#scrollTo(anchor * this.viewSize, reason)
            return
        }
        const { pages } = this
        if (!pages) return
        const textPages = pages - 2
        const newPage = Math.round(anchor * (textPages - 1))
        await this.#scrollToPage(newPage + 1, reason)
    }
    #getVisibleRange() {
        if (this.scrolled) return getVisibleRange(this.#view.document,
            this.start + this.#margin, this.end - this.#margin, this.#getRectMapper())
        const size = this.#rtl ? -this.size : this.size
        return getVisibleRange(this.#view.document,
            this.start - size, this.end - size, this.#getRectMapper())
    }
    #afterScroll(reason) {
        const range = this.#getVisibleRange()
        this.#lastVisibleRange = range
        this.#lastOffset = this.start
        this.#layoutOffset = this.#viewOffset()
        // don't set new anchor if relocation was to scroll to anchor
        if (reason !== 'selection' && reason !== 'navigation' && reason !== 'anchor')
            this.#anchor = range
        else this.#justAnchored = true

        const index = this.#index
        const detail = { reason, range, index }
        if (this.scrolled) detail.fraction = this.start / this.viewSize
        else if (this.pages > 0) {
            const { page, pages } = this
            this.#header.style.visibility = page > 1 ? 'visible' : 'hidden'
            detail.fraction = (page - 1) / (pages - 2)
            detail.size = 1 / (pages - 2)
        }
        this.dispatchEvent(new CustomEvent('relocate', { detail }))
    }
    async #display(promise) {
        const { index, src, anchor, onLoad, select } = await promise
        this.#index = index
        const hasFocus = this.#view?.document?.hasFocus()
        if (src) {
            const view = this.#createView()
            const afterLoad = doc => {
                if (doc.head) {
                    const $styleBefore = doc.createElement('style')
                    doc.head.prepend($styleBefore)
                    const $style = doc.createElement('style')
                    doc.head.append($style)
                    this.#styleMap.set(doc, [$styleBefore, $style])
                }
                onLoad?.({ doc, index })
            }
            const beforeRender = this.#beforeRender.bind(this)
            await view.load(src, afterLoad, beforeRender)
            this.dispatchEvent(new CustomEvent('create-overlayer', {
                detail: {
                    doc: view.document, index,
                    attach: overlayer => view.overlayer = overlayer,
                },
            }))
            this.#view = view
        }
        await this.scrollToAnchor((typeof anchor === 'function'
            ? anchor(this.#view.document) : anchor) ?? 0, select)
        if (hasFocus) this.focusView()
        this.#lastOffset = this.start
        this.#fillNeighbors()
    }
    #canGoToIndex(index) {
        return index >= 0 && index <= this.sections.length - 1
    }
    async #goTo({ index, anchor, select}) {
        if (!this.#canGoToIndex(index)) return
        const cached = this.continuous && this.#views.get(index)
        if (cached) {
            this.#index = index
            this.#view = cached
            this.#layoutOffset = this.#viewOffset()
            await this.#display({ index, anchor, select })
            return
        }
        if (index === this.#index) await this.#display({ index, anchor, select })
        else {
            const oldIndex = this.#index
            const onLoad = detail => {
                this.sections[oldIndex]?.unload?.()
                this.setStyles(this.#styles)
                this.dispatchEvent(new CustomEvent('load', { detail }))
            }
            await this.#display(Promise.resolve(this.sections[index].load())
                .then(src => ({ index, src, anchor, onLoad, select }))
                .catch(e => {
                    console.warn(e)
                    console.warn(new Error(`Failed to load section ${index}`))
                    return {}
                }))
        }
    }
    async goTo(target) {
        if (this.#locked) return
        const resolved = await target
        if (this.#canGoToIndex(resolved.index)) return this.#goTo(resolved)
    }
    #scrollPrev(distance) {
        if (!this.#view) return true
        if (this.continuous) {
            this.scrollContinuous(-(distance ?? this.size))
            this.#fillNeighbors()
            return false
        }
        if (this.scrolled) {
            if (this.start > 0) return this.#scrollTo(
                Math.max(0, this.start - (distance ?? this.size)), null, true)
            return true
        }
        if (this.atStart) return
        const page = this.page - 1
        return this.#scrollToPage(page, 'page', true).then(() => page <= 0)
    }
    #scrollNext(distance) {
        if (!this.#view) return true
        if (this.continuous) {
            this.scrollContinuous(distance ?? this.size)
            this.#fillNeighbors()
            return false
        }
        if (this.scrolled) {
            if (this.viewSize - this.end > 2) return this.#scrollTo(
                Math.min(this.viewSize, distance ? this.start + distance : this.end), null, true)
            return true
        }
        if (this.atEnd) return
        const page = this.page + 1
        const pages = this.pages
        return this.#scrollToPage(page, 'page', true).then(() => page >= pages - 1)
    }
    get atStart() {
        return this.#adjacentIndex(-1) == null && this.page <= 1
    }
    get atEnd() {
        return this.#adjacentIndex(1) == null && this.page >= this.pages - 2
    }
    #adjacentIndex(dir, from = this.#index) {
        for (let index = from + dir; this.#canGoToIndex(index); index += dir)
            if (this.sections[index]?.linear !== 'no') return index
    }
    async #turnPage(dir, distance) {
        if (this.#locked) return
        this.#locked = true
        const prev = dir === -1
        const shouldGo = await (prev ? this.#scrollPrev(distance) : this.#scrollNext(distance))
        if (shouldGo) await this.#goTo({
            index: this.#adjacentIndex(dir),
            anchor: prev ? () => 1 : () => 0,
        })
        if (shouldGo || !this.hasAttribute('animated')) await wait(100)
        this.#locked = false
    }
    prev(distance) {
        return this.#turnPage(-1, distance)
    }
    next(distance) {
        return this.#turnPage(1, distance)
    }
    prevSection() {
        return this.goTo({ index: this.#adjacentIndex(-1) })
    }
    nextSection() {
        return this.goTo({ index: this.#adjacentIndex(1) })
    }
    firstSection() {
        const index = this.sections.findIndex(section => section.linear !== 'no')
        return this.goTo({ index })
    }
    lastSection() {
        const index = this.sections.findLastIndex(section => section.linear !== 'no')
        return this.goTo({ index })
    }
    flushLocation() {
        if (!this.#view) return
        this.#selectScrolledView()
        this.#afterScroll('scroll')
    }
    getContents() {
        if (this.continuous && this.#view) return [...this.#views]
            .sort(([a], [b]) => a === this.#index ? -1 : b === this.#index ? 1 : a - b)
            .map(([index, view]) => ({ index, doc: view.document, overlayer: view.overlayer }))
        if (this.#view) return [{
            index: this.#index,
            overlayer: this.#view.overlayer,
            doc: this.#view.document,
        }]
        return []
    }
    setStyles(styles) {
        this.#styles = styles
        for (const view of this.#views.values()) this.#applyDocumentStyles(view.document)
    }
    #applyDocumentStyles(doc) {
        const styles = this.#styles
        const $$styles = this.#styleMap.get(doc)
        if (!$$styles) return
        const [$beforeStyle, $style] = $$styles
        if (Array.isArray(styles)) {
            const [beforeStyle, style] = styles
            $beforeStyle.textContent = beforeStyle
            $style.textContent = style
        } else $style.textContent = styles

        // NOTE: needs `requestAnimationFrame` in Chromium
        requestAnimationFrame(() =>
            { if (this.#view) this.#background.style.background = getBackground(this.#view.document) })

        // needed because the resize observer doesn't work in Firefox
        doc?.fonts?.ready?.then(() => {
            for (const view of this.#views.values()) if (view.document === doc) view.expand()
        })
    }
    focusView() {
        this.#view.document.defaultView.focus()
    }
    destroy() {
        this.#epoch++
        this.#observer.disconnect()
        for (const [index, view] of this.#views) {
            view.destroy()
            this.sections[index]?.unload?.()
        }
        this.#views.clear()
        this.#view = null
        this.sections[this.#index]?.unload?.()
        this.#mediaQuery.removeEventListener('change', this.#mediaQueryListener)
    }
}

customElements.define('foliate-paginator', Paginator)
