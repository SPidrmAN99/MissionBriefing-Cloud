import React, { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type PointerEvent } from 'react'
import {
  ArrowUp, BookOpen, Check, ChevronDown, Copy, ExternalLink, FileSpreadsheet,
  FileText, Filter, Folder, Image as ImageIcon, Link2, LoaderCircle, Maximize2,
  MessageSquarePlus, Monitor, Moon, Paperclip, PanelLeftClose, PanelLeftOpen,
  PanelRightClose, PanelRightOpen, Plus, Presentation, Search, Settings2, Sparkles, Sun,
  Trash2, Upload, UserRound, X, ZoomIn, ZoomOut, Network,
} from 'lucide-react'
import ReactMarkdown, { type Components } from 'react-markdown'
import remarkGfm from 'remark-gfm'
import remarkMath from 'remark-math'
import rehypeSanitize from 'rehype-sanitize'
import rehypeHighlight from 'rehype-highlight'
import rehypeKatex from 'rehype-katex'
import 'highlight.js/styles/github.css'
import 'katex/dist/katex.min.css'
import './mission.css'

type Conversation = { id: string; title: string; activeSourceId: string | null; sourceCount: number; lastMessage: string | null; createdAt: string; updatedAt: string }
type Location = { kind?: string; label?: string; page?: number; slide?: number; sheet?: string; heading?: string; paragraph?: number }
type GraphNode = { id: string; name: string; type?: string; description?: string; evidence?: string[] | string; source_locations?: Location[] }
type GraphRelation = { source: string; target: string; type?: string; evidence?: string[] | string; source_locations?: Location[] }
type Asset = { filename: string; path?: string; url: string; source_location?: Location; source_reference?: string; alt_text?: string }
type Citation = { nodeId: string; nodeName: string; sourceId?: string; location: Location; evidence?: string }
type Attachment = { filename: string; storedName?: string; contentType: string; url: string }
type WebSource = { id: string; title: string; url: string; snippet?: string; publisher?: string; published?: string | null }
type Message = { id: string; sourceId: string | null; role: 'user' | 'assistant'; content: string; citations: Citation[]; assets: Asset[]; attachments?: Attachment[]; webSources?: WebSource[]; activities?: string[]; analysisSummary?: string | null; createdAt: string }
type Source = { id: string; name: string; source: string; format: string; metadata: Record<string, unknown>; diagnostics: Record<string, unknown>; nodes: GraphNode[]; relations: GraphRelation[]; images: Asset[]; counts: { nodes: number; relations: number; images: number }; createdAt: string }
type ConversationData = { id: string; title: string; activeSourceId: string | null; sources: Source[]; activeSource: Source | null; messages: Message[] }
type Progress = { state: string; stage: string; message: string; current: number; total: number; progress: number; conversationId?: string; sourceId?: string }
type PositionedNode = GraphNode & { x: number; y: number; degree: number; color: string }
type Theme = 'light' | 'dark' | 'system'
type ModelOption = { id: string; name: string; capabilities: string[] }

const markdownComponents: Components = {
  a: ({ href, children }) => {
    if (!href) return <>{children}</>
    try {
      const url = new URL(href, window.location.href)
      if (url.protocol !== 'http:' && url.protocol !== 'https:') return <>{children}</>
      const external = url.origin !== window.location.origin
      return <a href={url.href} target={external ? '_blank' : undefined} rel={external ? 'noopener noreferrer nofollow' : undefined}>{children}</a>
    } catch { return <>{children}</> }
  },
  table: ({ children }) => <div className="markdown-table-scroll"><table>{children}</table></div>,
  pre: ({ children }) => {
    const code = React.Children.toArray(children).find(React.isValidElement) as React.ReactElement<{ children?: React.ReactNode; className?: string }> | undefined
    const text = code ? React.Children.toArray(code.props.children).map(child => typeof child === 'string' ? child : '').join('') : ''
    const language = code?.props.className?.match(/language-([\w-]+)/)?.[1] || 'Code'
    return <div className="markdown-code-block"><div className="markdown-code-toolbar"><span>{language}</span><button type="button" onClick={() => void navigator.clipboard.writeText(text)} aria-label="Copy code"><Copy size={12} />Copy</button></div><pre>{children}</pre></div>
  },
}

function MarkdownContent({ content }: { content: string }) {
  return <div className="markdown-content"><ReactMarkdown remarkPlugins={[remarkGfm, remarkMath]} rehypePlugins={[rehypeSanitize, rehypeKatex, rehypeHighlight]} components={markdownComponents}>{content}</ReactMarkdown></div>
}

const nodeColors = ['#61a58b', '#688fc4', '#ad85c7', '#ca945c', '#5c9ba6', '#c67f84', '#8a9f62', '#b77fa6']
const acceptedTypes = '.pdf,.docx,.pptx,.xlsx,.md,.txt,.rst,.log,.html,.htm'

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, init)
  const data = await response.json().catch(() => ({}))
  if (!response.ok) throw new Error(data.detail || `Request failed (${response.status})`)
  return data as T
}

function formatLocation(location?: Location) {
  if (!location) return 'Source'
  if (location.page) return `Page ${location.page}`
  if (location.slide) return `Slide ${location.slide}`
  if (location.sheet) return `Worksheet · ${location.sheet}`
  if (location.heading) return `Heading · ${location.heading}`
  if (location.label) return location.label
  if (location.paragraph) return `Paragraph ${location.paragraph}`
  return location.kind ?? 'Source'
}

function shortTime(value: string) {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? '' : new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit' }).format(date)
}

function formatSize(size: number) {
  if (size < 1024 * 1024) return `${Math.max(1, Math.round(size / 1024))} KB`
  return `${(size / (1024 * 1024)).toFixed(1)} MB`
}

function layoutGraph(nodes: GraphNode[], relations: GraphRelation[]): PositionedNode[] {
  if (!nodes.length) return []
  const degree = new Map<string, number>()
  relations.forEach(edge => {
    degree.set(edge.source, (degree.get(edge.source) ?? 0) + 1)
    degree.set(edge.target, (degree.get(edge.target) ?? 0) + 1)
  })
  const points = nodes.map((node, index) => {
    const angle = index * Math.PI * (3 - Math.sqrt(5))
    const radius = 65 + Math.sqrt(index + 1) * Math.min(38, 390 / Math.sqrt(nodes.length))
    return { node, x: 600 + Math.cos(angle) * radius, y: 425 + Math.sin(angle) * radius, vx: 0, vy: 0 }
  })
  const index = new Map(points.map((point, i) => [point.node.id, i]))
  const edges = relations.flatMap(edge => {
    const a = index.get(edge.source), b = index.get(edge.target)
    return a === undefined || b === undefined ? [] : [[a, b] as const]
  })

  for (let iteration = 0; iteration < 44; iteration += 1) {
    const fx = new Float64Array(points.length), fy = new Float64Array(points.length)
    for (let a = 0; a < points.length; a += 1) {
      const first = points[a]
      for (let b = a + 1; b < points.length; b += 1) {
        const second = points[b]
        const dx = second.x - first.x, dy = second.y - first.y
        const d2 = Math.max(180, dx * dx + dy * dy), distance = Math.sqrt(d2)
        const push = Math.min(1.8, 16000 / d2)
        const px = dx / distance * push, py = dy / distance * push
        fx[a] -= px; fy[a] -= py; fx[b] += px; fy[b] += py
      }
      fx[a] += (600 - first.x) * 0.00042
      fy[a] += (425 - first.y) * 0.00042
    }
    edges.forEach(([a, b]) => {
      const dx = points[b].x - points[a].x, dy = points[b].y - points[a].y
      const distance = Math.max(1, Math.hypot(dx, dy)), pull = (distance - 118) * 0.0011
      fx[a] += dx / distance * pull; fy[a] += dy / distance * pull
      fx[b] -= dx / distance * pull; fy[b] -= dy / distance * pull
    })
    points.forEach((point, i) => {
      point.vx = (point.vx + fx[i]) * 0.76
      point.vy = (point.vy + fy[i]) * 0.76
      point.x = Math.max(35, Math.min(1165, point.x + point.vx))
      point.y = Math.max(35, Math.min(815, point.y + point.vy))
    })
  }

  return points.map(({ node, x, y }) => {
    let hash = 0
    for (const char of (node.type || 'concept').toLowerCase()) hash = (hash * 31 + char.charCodeAt(0)) | 0
    return { ...node, x, y, degree: degree.get(node.id) ?? 0, color: nodeColors[Math.abs(hash) % nodeColors.length] }
  })
}

function App() {
  const [conversations, setConversations] = useState<Conversation[]>([])
  const [activeId, setActiveId] = useState<string | null>(null)
  const [workspace, setWorkspace] = useState<ConversationData | null>(null)
  const [theme, setTheme] = useState<Theme>(() => (localStorage.getItem('missionbriefing-theme') as Theme) || 'system')
  const [sidebarOpen, setSidebarOpen] = useState(true)
  const [historyRequested, setHistoryRequested] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [betaNoticeOpen, setBetaNoticeOpen] = useState(false)
  const [profileOpen, setProfileOpen] = useState(false)
  const [historySearch, setHistorySearch] = useState('')
  const [draft, setDraft] = useState('')
  const [linkMode, setLinkMode] = useState(false)
  const [file, setFile] = useState<File | null>(null)
  const [imageFiles, setImageFiles] = useState<File[]>([])
  const [modelOptions, setModelOptions] = useState<ModelOption[]>([])
  const [selectedModel, setSelectedModel] = useState(() => localStorage.getItem('missionbriefing-model') || '')
  const [busy, setBusy] = useState<'source' | 'chat' | 'image' | null>(null)
  const [progress, setProgress] = useState<Progress | null>(null)
  const [researchStatus, setResearchStatus] = useState<{ stage: string; message: string } | null>(null)
  const [error, setError] = useState('')
  const [backendOnline, setBackendOnline] = useState(false)
  const [chatWidth, setChatWidth] = useState(52)
  const [chatCollapsed, setChatCollapsed] = useState(false)
  const [graphCollapsed, setGraphCollapsed] = useState(false)
  const [assetStripOpen, setAssetStripOpen] = useState(true)
  const [selectedAsset, setSelectedAsset] = useState<Asset | null>(null)
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null)
  const [graphSearch, setGraphSearch] = useState('')
  const [nodeType, setNodeType] = useState('all')
  const [zoom, setZoom] = useState(1)
  const [pan, setPan] = useState({ x: 0, y: 0 })
  const [dragOver, setDragOver] = useState(false)
  const fileInputRef = useRef<HTMLInputElement>(null)
  const imageInputRef = useRef<HTMLInputElement>(null)
  const pointerRef = useRef<{ id: number; x: number; y: number; panX: number; panY: number } | null>(null)
  const resizeRef = useRef<{ x: number; width: number } | null>(null)

  const activeSource = workspace?.activeSource ?? null
  const messages = workspace?.messages ?? []
  const graphNodes = activeSource?.nodes ?? []
  const graphRelations = activeSource?.relations ?? []
  const assets = activeSource?.images ?? []
  const positionedNodes = useMemo(() => layoutGraph(graphNodes, graphRelations), [graphNodes, graphRelations])
  const nodeTypes = useMemo(() => [...new Set(graphNodes.map(node => node.type || 'Concept'))].sort(), [graphNodes])
  const visibleNodes = useMemo(() => positionedNodes.filter(node =>
    (nodeType === 'all' || (node.type || 'Concept') === nodeType) &&
    (!graphSearch.trim() || node.name.toLowerCase().includes(graphSearch.trim().toLowerCase()) || (node.description || '').toLowerCase().includes(graphSearch.trim().toLowerCase()))
  ), [positionedNodes, nodeType, graphSearch])
  const visibleIds = useMemo(() => new Set(visibleNodes.map(node => node.id)), [visibleNodes])
  const visibleRelations = useMemo(() => graphRelations.filter(edge => visibleIds.has(edge.source) && visibleIds.has(edge.target)), [graphRelations, visibleIds])
  const selectedNode = positionedNodes.find(node => node.id === selectedNodeId) ?? positionedNodes[0]
  const selectedNodeRelations = selectedNode ? graphRelations.filter(edge => edge.source === selectedNode.id || edge.target === selectedNode.id) : []
  const filteredConversations = conversations.filter(item => `${item.title} ${item.lastMessage || ''}`.toLowerCase().includes(historySearch.toLowerCase()))

  const refreshConversations = useCallback(async () => {
    const list = await api<Conversation[]>('/api/conversations')
    setConversations(list)
    return list
  }, [])

  const loadConversation = useCallback(async (id: string) => {
    const data = await api<ConversationData>(`/api/conversations/${id}`)
    setActiveId(id)
    setWorkspace(data)
    setSelectedNodeId(data.activeSource?.nodes?.[0]?.id ?? null)
    setZoom(1); setPan({ x: 0, y: 0 })
    return data
  }, [])

  useEffect(() => {
    const effectiveTheme = theme === 'system'
      ? (window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light')
      : theme
    document.documentElement.dataset.theme = effectiveTheme
    localStorage.setItem('missionbriefing-theme', theme)
  }, [theme])

  useEffect(() => {
    api<{ default: string; models: ModelOption[] }>('/api/models').then(data => {
      setModelOptions(data.models)
      setSelectedModel(current => data.models.some(model => model.id === current) ? current : data.default)
    }).catch(() => setModelOptions([]))
  }, [])
  useEffect(() => { if (selectedModel) localStorage.setItem('missionbriefing-model', selectedModel) }, [selectedModel])
  useEffect(() => {
    if (!imageFiles.length) return
    const visionModel = modelOptions.find(model => model.capabilities.includes('vision'))
    if (visionModel && selectedModel !== visionModel.id) setSelectedModel(visionModel.id)
  }, [imageFiles.length, modelOptions, selectedModel])

  useEffect(() => {
    api<{ status: string }>('/api/health').then(() => setBackendOnline(true)).catch(() => setBackendOnline(false))
    refreshConversations().then(list => {
      if (list.length) void loadConversation(list[0].id).catch(() => undefined)
    }).catch(() => setBackendOnline(false))
  }, [refreshConversations, loadConversation])

  useEffect(() => {
    if (busy !== 'source') return
    let polling = false
    const poll = async () => {
      if (polling) return
      polling = true
      try { setProgress(await api<Progress>('/api/status')) } catch { /* the source request reports the failure */ }
      polling = false
    }
    void poll()
    const interval = window.setInterval(poll, 900)
    return () => window.clearInterval(interval)
  }, [busy])

  useEffect(() => {
    if ((busy !== 'chat' && busy !== 'image') || !activeId) { setResearchStatus(null); return }
    let polling = false
    const poll = async () => {
      if (polling) return
      polling = true
      try { setResearchStatus(await api<{ stage: string; message: string }>(`/api/conversations/${activeId}/research-status`)) } catch { /* request completion reports errors */ }
      polling = false
    }
    void poll()
    const interval = window.setInterval(poll, 850)
    return () => window.clearInterval(interval)
  }, [busy, activeId])

  const startNewConversation = () => {
    if (busy) return
    setActiveId(null); setWorkspace(null); setDraft(''); setFile(null); setImageFiles([]); setError('')
    setSelectedNodeId(null); setGraphSearch(''); setNodeType('all')
  }

  const requestNewConversation = () => {
    if (!busy) setBetaNoticeOpen(true)
  }

  const confirmNewConversation = () => {
    setBetaNoticeOpen(false)
    startNewConversation()
  }

  const ensureConversation = async () => {
    if (activeId) return activeId
    const created = await api<Conversation>('/api/conversations', { method: 'POST' })
    setConversations(current => [created, ...current])
    setActiveId(created.id)
    const initialWorkspace = await api<ConversationData>(`/api/conversations/${created.id}`)
    setWorkspace(initialWorkspace)
    return created.id
  }

  const processSource = async (kind: 'file' | 'article', selectedFile?: File, url?: string) => {
    if (busy) return
    setError('')
    setBusy('source')
    setProgress({ state: 'processing', stage: 'extracting', message: 'Starting the full learning pipeline', current: 0, total: 0, progress: 2 })
    try {
      const conversationId = await ensureConversation()
      let accepted: { state: string; conversationId: string; sourceId: string }
      if (kind === 'file' && selectedFile) {
        const form = new FormData()
        form.append('file', selectedFile)
        accepted = await api<{ state: string; conversationId: string; sourceId: string }>(`/api/conversations/${conversationId}/sources/upload`, { method: 'POST', body: form })
      } else {
        accepted = await api<{ state: string; conversationId: string; sourceId: string }>(`/api/conversations/${conversationId}/sources/article`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ url }),
        })
      }
      const deadline = Date.now() + 15 * 60 * 1000
      let data: Source | undefined
      while (Date.now() < deadline) {
        await new Promise(resolve => window.setTimeout(resolve, 1000))
        const status = await api<Progress>('/api/status')
        if (status.sourceId !== accepted.sourceId) continue
        setProgress(status)
        if (status.state === 'failed') throw new Error(status.message || 'Source processing failed.')
        if (status.state === 'complete') {
          const completed = await api<ConversationData>(`/api/conversations/${conversationId}`)
          data = completed.sources.find(source => source.id === accepted.sourceId)
          if (!data) throw new Error('Processing finished, but the source was not saved. Please retry once.')
          break
        }
      }
      if (!data) throw new Error('This source is taking longer than expected. Check the progress and try again if it failed.')
      await refreshConversations()
      await loadConversation(conversationId)
      setSelectedNodeId(data.nodes[0]?.id ?? null)
      setFile(null); setDraft(''); setLinkMode(false); setError('')
      setImageFiles([])
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'The source could not be processed.')
    } finally {
      setBusy(null)
    }
  }

  const sendMessage = async (event: FormEvent) => {
    event.preventDefault()
    if (busy) return
    if (file) {
      await processSource('file', file)
      return
    }
    const text = draft.trim()
    if (imageFiles.length) {
      const submittedImages = imageFiles
      const localUrls = submittedImages.map(image => URL.createObjectURL(image))
      setImageFiles([]); setError(''); setDraft(''); setBusy('image')
      try {
        const conversationId = await ensureConversation()
        setActiveId(conversationId)
        const form = new FormData()
        form.append('query', text)
        const visionModel = modelOptions.find(model => model.capabilities.includes('vision'))
        const imageModel = visionModel?.id || selectedModel
        setSelectedModel(imageModel)
        form.append('model', imageModel)
        submittedImages.forEach(image => form.append('images', image))
        const optimistic: Message = { id: `pending-${Date.now()}`, sourceId: activeSource?.id ?? null, role: 'user', content: text || 'Analyze these image(s).', citations: [], assets: [], attachments: submittedImages.map((image, index) => ({ filename: image.name, contentType: image.type, url: localUrls[index] })), createdAt: new Date().toISOString() }
        setWorkspace(current => current ? { ...current, messages: [...current.messages, optimistic] } : {
          id: conversationId, title: 'New briefing', activeSourceId: null, sources: [], activeSource: null, messages: [optimistic],
        })
        await api(`/api/conversations/${conversationId}/chat/images`, { method: 'POST', body: form })
        await refreshConversations()
        await loadConversation(conversationId)
        setImageFiles([]); setError('')
      } catch (cause) {
        const detail = cause instanceof Error ? cause.message : 'Image analysis failed.'
        setError(detail)
        if (activeId) await loadConversation(activeId).catch(() => undefined)
      } finally {
        localUrls.forEach(url => URL.revokeObjectURL(url))
        setBusy(null)
      }
      return
    }
    if (!text) return
    if (linkMode || /^https?:\/\//i.test(text)) {
      await processSource('article', undefined, text)
      return
    }
    setError(''); setDraft(''); setBusy('chat')
    let conversationId = activeId
    try { conversationId = await ensureConversation() } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'The briefing could not be created.')
      setBusy(null); return
    }
    setActiveId(conversationId)
    const optimistic: Message = { id: `pending-${Date.now()}`, sourceId: activeSource?.id ?? null, role: 'user', content: text, citations: [], assets: [], createdAt: new Date().toISOString() }
    setWorkspace(current => current ? { ...current, messages: [...current.messages, optimistic] } : current)
    try {
      await api(`/api/conversations/${conversationId}/chat`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ query: text, model: selectedModel }) })
      const refreshed = await loadConversation(conversationId)
      setSelectedNodeId(current => current ?? refreshed.activeSource?.nodes[0]?.id ?? null)
      await refreshConversations()
    } catch (cause) {
      const detail = cause instanceof Error ? cause.message : 'Answer generation failed.'
      setError(detail)
      await loadConversation(conversationId).catch(() => undefined)
    } finally {
      setBusy(null)
    }
  }

  const activateSource = async (sourceId: string) => {
    if (!activeId || busy) return
    const data = await api<ConversationData>(`/api/conversations/${activeId}/sources/${sourceId}/activate`, { method: 'POST' })
    setWorkspace(data); setSelectedNodeId(data.activeSource?.nodes[0]?.id ?? null)
    setZoom(1); setPan({ x: 0, y: 0 })
  }

  const renameConversation = async () => {
    if (!activeId || !workspace) return
    const title = window.prompt('Rename this briefing', workspace.title)
    if (!title?.trim()) return
    await api(`/api/conversations/${activeId}`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ title: title.trim() }) })
    await loadConversation(activeId); await refreshConversations()
  }

  const removeConversation = async (conversation: Conversation) => {
    if (!window.confirm(`Delete “${conversation.title}” and its local sources? This cannot be undone.`)) return
    await api(`/api/conversations/${conversation.id}`, { method: 'DELETE' })
    const remaining = await refreshConversations()
    if (activeId === conversation.id) {
      if (remaining[0]) await loadConversation(remaining[0].id)
      else startNewConversation()
    }
  }

  const handleFile = (selected: File | undefined) => {
    if (!selected) return
    setError(''); setLinkMode(false); setImageFiles([]); setFile(selected)
  }

  const handleImages = (selected: File[]) => {
    if (!selected.length) return
    const supported = selected.filter(image => ['image/png', 'image/jpeg', 'image/webp'].includes(image.type))
    if (!supported.length) { setError('Choose PNG, JPEG, or WebP images.'); return }
    if (supported.length > 5) { setError('Attach up to five images at a time.'); return }
    setFile(null); setLinkMode(false); setError('')
    setImageFiles(current => [...current, ...supported].slice(0, 5))
  }

  const removeImage = (index: number) => setImageFiles(current => current.filter((_, itemIndex) => itemIndex !== index))

  const handleResizeStart = (event: PointerEvent<HTMLDivElement>) => {
    event.currentTarget.setPointerCapture(event.pointerId)
    resizeRef.current = { x: event.clientX, width: chatWidth }
    const move = (moveEvent: globalThis.PointerEvent) => {
      if (!resizeRef.current) return
      const delta = ((moveEvent.clientX - resizeRef.current.x) / window.innerWidth) * 100
      setChatWidth(Math.max(32, Math.min(68, resizeRef.current.width + delta)))
    }
    const end = () => { resizeRef.current = null; window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', end) }
    window.addEventListener('pointermove', move); window.addEventListener('pointerup', end)
  }

  const startPan = (event: PointerEvent<SVGSVGElement>) => {
    if ((event.target as Element).closest('[data-node]')) return
    const rect = event.currentTarget.getBoundingClientRect()
    pointerRef.current = { id: event.pointerId, x: event.clientX, y: event.clientY, panX: pan.x, panY: pan.y }
    event.currentTarget.setPointerCapture(event.pointerId)
    event.currentTarget.dataset.scaleX = String(1200 / rect.width)
    event.currentTarget.dataset.scaleY = String(850 / rect.height)
  }
  const movePan = (event: PointerEvent<SVGSVGElement>) => {
    const start = pointerRef.current
    if (!start || start.id !== event.pointerId) return
    setPan({ x: start.panX + (event.clientX - start.x) * Number(event.currentTarget.dataset.scaleX || 1),
             y: start.panY + (event.clientY - start.y) * Number(event.currentTarget.dataset.scaleY || 1) })
  }
  const endPan = () => { pointerRef.current = null }

  const deleteMessageCopy = async (text: string) => {
    try { await navigator.clipboard.writeText(text) } catch { setError('Clipboard access is not available in this browser.') }
  }

  const handleDrop = (event: React.DragEvent<HTMLElement>) => {
    event.preventDefault(); setDragOver(false)
    const incoming = Array.from(event.dataTransfer.files || [])
    const imageItems = incoming.filter(item => item.type.startsWith('image/'))
    const documentItem = incoming.find(item => !item.type.startsWith('image/'))
    if (imageItems.length) handleImages(imageItems)
    else if (documentItem) handleFile(documentItem)
  }

  const isInitial = !activeId && conversations.length === 0

  return <div className="app-shell" onDragOver={event => { event.preventDefault(); setDragOver(true) }} onDragLeave={event => { if (event.currentTarget === event.target) setDragOver(false) }} onDrop={handleDrop}>
    <header className="topbar">
      <button className="icon-button sidebar-toggle" onClick={() => { const visible = sidebarOpen && (!isInitial || historyRequested); setHistoryRequested(true); setSidebarOpen(!visible) }} aria-label={sidebarOpen && (!isInitial || historyRequested) ? 'Hide history and briefing sidebar' : 'Show history and briefing sidebar'} title="History and briefings">{sidebarOpen && (!isInitial || historyRequested) ? <PanelLeftClose size={17} /> : <PanelLeftOpen size={17} />}</button>
      <div className="brand-lockup"><span className="brand-symbol"><Sparkles size={16} /></span><span>MissionBriefing</span><span className="brand-divider" /><span className="brand-beta" role="note"><span aria-hidden="true">⚠</span> Beta version · Subscription tools coming soon</span></div>
      <div className="topbar-spacer" />
      {conversations.length > 0 && <label className="workspace-select"><span>Briefing</span><select aria-label="Switch briefing" value={activeId ?? ''} onChange={event => event.target.value ? void loadConversation(event.target.value) : requestNewConversation()}><option value="">New briefing</option>{conversations.map(item => <option value={item.id} key={item.id}>{item.title}</option>)}</select><ChevronDown size={13} /></label>}
      <span className={`connection-state ${backendOnline ? 'connected' : ''}`} title={backendOnline ? 'Pipeline connected' : 'Connecting to the local pipeline'}><i />{backendOnline ? 'Pipeline ready' : 'Connecting'}</span>
      <label className="theme-control" title="Color theme"><span className="theme-icon">{theme === 'light' ? <Sun size={15} /> : theme === 'dark' ? <Moon size={15} /> : <Monitor size={15} />}</span><select value={theme} onChange={event => setTheme(event.target.value as Theme)} aria-label="Theme"><option value="system">System</option><option value="light">Light</option><option value="dark">Dark</option></select></label>
      <div className="profile-wrap"><button className="profile-button" onClick={() => { setProfileOpen(value => !value); setSettingsOpen(false) }} aria-label="Profile and preferences"><UserRound size={16} /></button>{profileOpen && <div className="floating-menu profile-menu"><strong>Local workspace</strong><span>Personal learning space</span><button onClick={() => { setProfileOpen(false); setSettingsOpen(true) }}><Settings2 size={14} /> Preferences</button></div>}</div>
    </header>

    <div className={`app-body ${sidebarOpen && (!isInitial || historyRequested) ? '' : 'sidebar-hidden'}`}>
      {sidebarOpen && (!isInitial || historyRequested) && <aside className="sidebar">
        <button className="new-briefing" onClick={requestNewConversation} disabled={busy !== null}><MessageSquarePlus size={16} />New briefing<span>⌘ N</span></button>
        <label className="history-search"><Search size={14} /><input value={historySearch} onChange={event => setHistorySearch(event.target.value)} placeholder="Search briefings" /></label>
        <div className="side-section-label">RECENT BRIEFINGS</div>
        <div className="conversation-list">{filteredConversations.map(item => <div className={`conversation-item ${activeId === item.id ? 'active' : ''}`} key={item.id}>
          <button className="conversation-select" onClick={() => void loadConversation(item.id)} disabled={busy !== null}><BookOpen size={15} /><span><strong>{item.title}</strong><small>{item.lastMessage || `${item.sourceCount} source${item.sourceCount === 1 ? '' : 's'}`}</small></span></button>
          <button className="conversation-delete" onClick={() => void removeConversation(item)} title="Delete briefing" aria-label={`Delete ${item.title}`}><Trash2 size={13} /></button>
        </div>)}{filteredConversations.length === 0 && <p className="sidebar-empty">{historySearch.trim() ? 'No matching briefings' : 'No saved briefings yet'}</p>}</div>
        {workspace && <div className="source-library"><div className="side-section-label">SOURCES <button onClick={() => fileInputRef.current?.click()} title="Add a source"><Plus size={14} /></button></div>
          {workspace.sources.map(source => <button className={`source-row ${source.id === workspace.activeSourceId ? 'selected' : ''}`} key={source.id} onClick={() => void activateSource(source.id)} disabled={busy !== null}><span className="source-type-icon">{source.format === 'PPTX' ? <Presentation size={14} /> : source.format === 'XLSX' ? <FileSpreadsheet size={14} /> : <FileText size={14} />}</span><span><strong>{source.name}</strong><small>{source.format} · {source.counts.nodes} concepts</small></span></button>)}
        </div>}
        <div className="sidebar-footer"><span className={backendOnline ? 'ready-dot' : ''} />{backendOnline ? 'Your sources stay in this workspace' : 'Local pipeline offline'}</div>
      </aside>}

      <main className="main-content">
        {busy === 'source' ? <ProcessingWorkspace progress={progress} sourceName={file?.name ?? draft.trim()} /> : workspace ? <>
          <div className="workspace-heading"><div><div className="workspace-kicker">ACTIVE BRIEFING</div><h1>{workspace.title}</h1></div><div className="heading-source">{activeSource ? <><Folder size={14} /><span>{activeSource.name}</span><span className="source-count-chip">{activeSource.counts.nodes} concepts</span></> : <><Sparkles size={14} /><span>Web research ready · add a source to build a graph</span></>}<button onClick={renameConversation} title="Rename briefing"><Settings2 size={14} /></button></div></div>
          <div className={`learning-panels ${chatCollapsed ? 'chat-is-collapsed' : ''} ${graphCollapsed ? 'graph-is-collapsed' : ''}`} style={{ gridTemplateColumns: chatCollapsed ? '42px 8px minmax(0,1fr)' : graphCollapsed ? 'minmax(0,1fr) 8px 42px' : `${chatWidth}% 8px minmax(0,1fr)` }}>
            {chatCollapsed ? <button className="collapsed-panel-button" onClick={() => setChatCollapsed(false)} title="Open conversation panel"><PanelLeftOpen size={16} /><span>Chat</span></button> : <ConversationPanel messages={messages} source={activeSource} busy={busy === 'chat' || busy === 'image'} busyMode={busy === 'chat' || busy === 'image' ? busy : null} researchStatus={researchStatus} onCopy={deleteMessageCopy} onAsset={setSelectedAsset} onCitationError={setError} composer={<Composer draft={draft} setDraft={setDraft} linkMode={linkMode} setLinkMode={setLinkMode} file={file} setFile={setFile} imageFiles={imageFiles} setImages={setImageFiles} onAddImages={handleImages} onRemoveImage={removeImage} imageInputRef={imageInputRef} busy={busy !== null} onSubmit={sendMessage} fileInputRef={fileInputRef} error={error} onClearError={() => setError('')} models={modelOptions} selectedModel={selectedModel} onModelChange={setSelectedModel} /> } onCollapse={() => setChatCollapsed(true)} />}
            <div className="panel-resizer" role="separator" aria-label="Resize chat and graph panels" onPointerDown={handleResizeStart} />
            {graphCollapsed ? <button className="collapsed-panel-button right-collapsed" onClick={() => setGraphCollapsed(false)} title="Open graph panel"><PanelRightOpen size={16} /><span>Graph</span></button> : <GraphPanel source={activeSource} nodes={positionedNodes} relations={graphRelations} visibleNodes={visibleNodes} visibleRelations={visibleRelations} nodeTypes={nodeTypes} selectedNode={selectedNode} selectedRelations={selectedNodeRelations} selectedNodeId={selectedNodeId} onSelectNode={setSelectedNodeId} search={graphSearch} setSearch={setGraphSearch} nodeType={nodeType} setNodeType={setNodeType} zoom={zoom} setZoom={setZoom} pan={pan} onPanStart={startPan} onPanMove={movePan} onPanEnd={endPan} onFit={() => { setZoom(1); setPan({ x: 0, y: 0 }) }} onCollapse={() => setGraphCollapsed(true)} onCitationError={setError} />}
          </div>
          <AssetStrip assets={assets} open={assetStripOpen} onToggle={() => setAssetStripOpen(value => !value)} onSelect={setSelectedAsset} source={activeSource} />
        </> : <WelcomeWorkspace isInitial={isInitial} file={file} setFile={setFile} imageFiles={imageFiles} setImages={setImageFiles} onAddImages={handleImages} onRemoveImage={removeImage} imageInputRef={imageInputRef} draft={draft} setDraft={setDraft} linkMode={linkMode} setLinkMode={setLinkMode} busy={busy !== null} onSubmit={sendMessage} fileInputRef={fileInputRef} error={error} onClearError={() => setError('')} models={modelOptions} selectedModel={selectedModel} onModelChange={setSelectedModel} />}
      </main>
    </div>

    {dragOver && <div className="drop-overlay"><div><Upload size={28} /><strong>Drop material or images here</strong><span>Documents, article files, or PNG, JPEG, and WebP images</span></div></div>}
    {selectedAsset && <AssetPreview asset={selectedAsset} source={activeSource} onClose={() => setSelectedAsset(null)} />}
    {settingsOpen && <div className="modal-backdrop" onClick={() => setSettingsOpen(false)}><section className="settings-modal" onClick={event => event.stopPropagation()}><button className="modal-close" onClick={() => setSettingsOpen(false)} aria-label="Close settings"><X size={16} /></button><div className="eyebrow">PREFERENCES</div><h2>Workspace settings</h2><p>Your color preference is saved on this device.</p><label className="settings-theme">Appearance<select value={theme} onChange={event => setTheme(event.target.value as Theme)}><option value="system">Use system setting</option><option value="light">Light</option><option value="dark">Dark</option></select></label></section></div>}
    {betaNoticeOpen && <div className="modal-backdrop beta-notice-backdrop"><section className="beta-notice-modal" role="dialog" aria-modal="true" aria-labelledby="beta-notice-title"><span className="beta-notice-icon" aria-hidden="true">⚠</span><div className="eyebrow">BETA NOTICE</div><h2 id="beta-notice-title">MissionBriefing is in beta</h2><p>This is a beta version. In the future, you may need a subscription to continue using this tool.</p><button type="button" className="beta-notice-okay" onClick={confirmNewConversation} autoFocus>Okay</button></section></div>}
  </div>
}

function Composer(props: { draft: string; setDraft: (value: string) => void; linkMode: boolean; setLinkMode: (value: boolean) => void; file: File | null; setFile: (value: File | null) => void; imageFiles: File[]; setImages: (files: File[]) => void; onAddImages: (files: File[]) => void; onRemoveImage: (index: number) => void; imageInputRef: React.RefObject<HTMLInputElement | null>; busy: boolean; onSubmit: (event: FormEvent) => void; fileInputRef: React.RefObject<HTMLInputElement | null>; error: string; onClearError: () => void; models: ModelOption[]; selectedModel: string; onModelChange: (model: string) => void }) {
  const { draft, setDraft, linkMode, setLinkMode, file, setFile, imageFiles, setImages, onAddImages, onRemoveImage, imageInputRef, busy, onSubmit, fileInputRef, error, onClearError, models, selectedModel, onModelChange } = props
  const articleMode = linkMode || /^https?:\/\//i.test(draft.trim())
  const imagePreviews = useMemo(() => imageFiles.map(image => ({ image, url: URL.createObjectURL(image) })), [imageFiles])
  useEffect(() => () => imagePreviews.forEach(preview => URL.revokeObjectURL(preview.url)), [imagePreviews])
  const handleDrop = (event: React.DragEvent<HTMLFormElement>) => {
    event.preventDefault(); event.stopPropagation()
    const incoming = Array.from(event.dataTransfer.files || [])
    const pastedImages = incoming.filter(item => item.type.startsWith('image/'))
    if (pastedImages.length) { setFile(null); setLinkMode(false); onAddImages(pastedImages); onClearError() }
    else if (incoming[0]) { setFile(incoming[0]); setImages([]); setLinkMode(false); onClearError() }
  }
  const handlePaste = (event: React.ClipboardEvent<HTMLTextAreaElement>) => {
    const pastedImages = Array.from(event.clipboardData.items).map(item => item.getAsFile()).filter((image): image is File => !!image && image.type.startsWith('image/'))
    if (pastedImages.length) { event.preventDefault(); setFile(null); onAddImages(pastedImages); onClearError() }
  }
  return <form className="message-composer" onSubmit={onSubmit} onDragOver={event => event.preventDefault()} onDrop={handleDrop}>
    {file && <div className="file-preview"><FileGlyph filename={file.name} /><span><strong>{file.name}</strong><small>{formatSize(file.size)} · ready to process</small></span><button type="button" onClick={() => setFile(null)} aria-label="Remove attachment"><X size={14} /></button></div>}
    {!!imagePreviews.length && <div className="image-attachment-list">{imagePreviews.map(({ image, url }, index) => <div className="image-attachment" key={`${image.name}-${index}`}><img src={url} alt={`Image attachment ${index + 1}: ${image.name}`} /><span>{image.name}</span><button type="button" onClick={() => onRemoveImage(index)} aria-label={`Remove ${image.name}`}><X size={12} /></button></div>)}</div>}
    {linkMode && <div className="link-mode-label"><Link2 size={14} /><span>Paste a public article URL in the message field</span><button type="button" onClick={() => setLinkMode(false)} aria-label="Exit article link mode"><X size={13} /></button></div>}
    <textarea aria-label={linkMode ? 'Article URL' : 'Message'} value={draft} onChange={event => setDraft(event.target.value)} onPaste={handlePaste} onKeyDown={event => { if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); event.currentTarget.form?.requestSubmit() } }} rows={2} disabled={busy} placeholder={linkMode ? 'https://example.com/article' : imageFiles.length ? 'Ask about these images or leave blank to analyze…' : 'Ask a question, add a source, or explore an idea…'} />
    {error && <div className="inline-error" role="alert">{error}</div>}
    <div className="composer-toolbar"><div className="composer-actions">
      <input ref={fileInputRef} type="file" className="hidden-input" accept={acceptedTypes} onChange={event => { setFile(event.target.files?.[0] ?? null); setImages([]); event.currentTarget.value = ''; setLinkMode(false); onClearError() }} />
      <input ref={imageInputRef} type="file" className="hidden-input" accept="image/png,image/jpeg,image/webp" multiple onChange={event => { onAddImages(Array.from(event.target.files || [])); event.currentTarget.value = '' }} />
      <button type="button" className="composer-tool" onClick={() => fileInputRef.current?.click()} disabled={busy}><Paperclip size={15} /><span>Attach</span></button>
      <button type="button" className="composer-tool" onClick={() => imageInputRef.current?.click()} disabled={busy}><ImageIcon size={15} /><span>Images</span></button>
      <button type="button" className={`composer-tool ${linkMode ? 'chosen' : ''}`} onClick={() => { setLinkMode(!linkMode); setFile(null); setImages([]); onClearError() }} disabled={busy}><Link2 size={15} /><span>Web link</span></button>
    </div><div className="composer-send-group">
      {!!models.length && <label className="model-picker" title="Choose the model deployment for this conversation"><Sparkles size={14} /><span>Model</span><select aria-label="Model deployment" value={selectedModel} onChange={event => onModelChange(event.target.value)} disabled={busy}>{models.map(model => <option key={model.id} value={model.id}>{model.name}{model.capabilities.includes('vision') ? ' · Vision' : ''}</option>)}</select></label>}
      <button type="submit" className="composer-send" disabled={busy || (!draft.trim() && !file && !imageFiles.length)} aria-label={file || articleMode ? 'Process source' : imageFiles.length ? 'Analyze images' : 'Send message'}>{busy ? <LoaderCircle size={16} className="spinner" /> : <ArrowUp size={17} />}</button>
    </div></div>
    <div className="composer-footnote">Documents · article URLs · paste, drop, or attach up to five images</div>
  </form>
}

function WelcomeWorkspace(props: { isInitial: boolean; file: File | null; setFile: (value: File | null) => void; imageFiles: File[]; setImages: (files: File[]) => void; onAddImages: (files: File[]) => void; onRemoveImage: (index: number) => void; imageInputRef: React.RefObject<HTMLInputElement | null>; draft: string; setDraft: (value: string) => void; linkMode: boolean; setLinkMode: (value: boolean) => void; busy: boolean; onSubmit: (event: FormEvent) => void; fileInputRef: React.RefObject<HTMLInputElement | null>; error: string; onClearError: () => void; models: ModelOption[]; selectedModel: string; onModelChange: (model: string) => void }) {
  return <section className="welcome-workspace"><div className="welcome-copy"><span className="welcome-emblem"><Sparkles size={20} /></span><div className="eyebrow">MISSIONBRIEFING</div><h1>{props.isInitial ? 'Start with what you want to learn.' : 'Add a source to this briefing.'}</h1><p>Bring your own material. We’ll map its ideas, show how they connect, and help you study the source.</p></div><Composer {...props} /><div className="welcome-support">Drop a file here or attach one · Your sources stay in your local workspace</div></section>
}

function ProcessingWorkspace({ progress, sourceName }: { progress: Progress | null; sourceName: string }) {
  const steps = [
    { id: 'extracting', label: 'Extracting text and structure' },
    { id: 'images', label: 'Discovering visual material' },
    { id: 'nodes', label: 'Generating concepts' },
    { id: 'relationships', label: 'Mapping relationships and citations' },
    { id: 'graph', label: 'Constructing and refining the graph' },
    { id: 'indexing', label: 'Indexing source and visual material' },
  ]
  const stageIndex = steps.findIndex(step => step.id === progress?.stage)
  return <section className="processing-workspace"><div className="processing-card"><div className="processing-orbit"><span /><i /><b /></div><div className="eyebrow">BUILDING YOUR BRIEFING</div><h1>{sourceName || 'Processing your source'}</h1><p className="processing-message">{progress?.message || 'Preparing extraction…'}</p><div className="processing-meter"><span style={{ width: `${progress?.progress ?? 3}%` }} /><strong>{progress?.progress ?? 3}%</strong></div><ol className="processing-steps">{steps.map((step, index) => <li key={step.id} className={index < stageIndex ? 'done' : index === stageIndex ? 'active' : ''}><span className="step-state">{index < stageIndex ? <Check size={12} /> : index === stageIndex ? <LoaderCircle size={12} className="spinner" /> : <i />}</span><span>{step.label}</span></li>)}</ol><small>Large documents can take a few minutes. You can follow each stage here.</small></div></section>
}

function ConversationPanel(props: { messages: Message[]; source: Source | null; busy: boolean; busyMode: 'chat' | 'image' | null; researchStatus: { stage: string; message: string } | null; onCopy: (text: string) => void; onAsset: (asset: Asset) => void; onCitationError: (message: string) => void; composer: React.ReactNode; onCollapse: () => void }) {
  const { messages, source, busy, busyMode, researchStatus, onCopy, onAsset, composer, onCollapse } = props
  const threadRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (threadRef.current) threadRef.current.scrollTop = threadRef.current.scrollHeight
  }, [messages.length, busy, researchStatus?.message])
  const citationHref = (citation: Citation) => {
    const citedSource = citation.sourceId || source?.id
    if (!citedSource) return '#'
    if (source?.id === citedSource && source.source.startsWith('http')) return source.source
    const page = citation.location.page ? `#page=${citation.location.page}` : ''
    return `/api/sources/${citedSource}/original${page}`
  }
  return <section className="chat-panel"><header className="panel-topline"><div><div className="eyebrow">CONVERSATION</div><h2>Learn from this source</h2></div><button className="icon-button" onClick={onCollapse} title="Collapse chat panel"><PanelLeftClose size={15} /></button></header>
    <div className="message-thread" ref={threadRef}>{messages.map(message => <article className={`chat-message ${message.role}`} key={message.id}>
      {message.role === 'assistant' && <span className="assistant-mark"><Sparkles size={13} /></span>}
      <div className="message-content"><div className="message-meta"><strong>{message.role === 'user' ? 'You' : 'MissionBriefing'}</strong><time>{shortTime(message.createdAt)}</time>{message.role === 'assistant' && <button className="copy-button" onClick={() => onCopy(message.content)} title="Copy answer"><Copy size={12} /></button>}</div><div className="message-body-text"><MarkdownContent content={message.content} /></div>
        {!!message.attachments?.length && <div className="message-attachments">{message.attachments.map((attachment, index) => <a key={`${attachment.storedName || attachment.filename}-${index}`} href={attachment.url} target="_blank" rel="noreferrer" title={attachment.filename}><img src={attachment.url} alt={attachment.filename} /><span>{attachment.filename}</span></a>)}</div>}
        {!!message.analysisSummary && <details className="analysis-summary"><summary><ImageIcon size={12} />Image analysis findings</summary><p>{message.analysisSummary}</p></details>}
        {!!message.activities?.length && <div className="activity-badges">{message.activities.map(activity => <span className={`activity-badge ${activity}`} key={activity}><i />{activity === 'web' ? 'Web research' : activity === 'image' ? 'Image analysis' : 'Corpus retrieval'}</span>)}</div>}
        {!!message.citations.length && <div className="citation-list">{message.citations.map((citation, index) => <a className="citation-chip" href={citationHref(citation)} target="_blank" rel="noreferrer" key={`${citation.nodeId}-${index}`} title={citation.evidence}><span>{index + 1}</span><strong>{citation.nodeName}</strong><small>{formatLocation(citation.location)}</small><ExternalLink size={11} /></a>)}</div>}
        {!!message.assets.length && <div className="answer-assets">{message.assets.map(asset => <button key={asset.filename} onClick={() => onAsset(asset)} title={`${asset.alt_text || asset.filename} · ${formatLocation(asset.source_location)}`}><img src={asset.url} alt={asset.alt_text || asset.filename} /><span>{formatLocation(asset.source_location)}</span></button>)}</div>}
        {!!message.webSources?.length && <div className="web-source-list"><span className="web-source-label">WEB SOURCES</span>{message.webSources.map((source, index) => <a className="web-source-card" key={`${source.id}-${index}`} href={source.url} target="_blank" rel="noopener noreferrer nofollow"><strong>{source.title}</strong><ExternalLink size={11} /><small>{[source.publisher, source.published].filter(Boolean).join(' · ')}</small>{source.snippet && <span>{source.snippet}</span>}</a>)}</div>}
      </div>
    </article>)}{busy && <div className="chat-thinking" role="status" aria-live="polite"><span className="assistant-mark"><Sparkles size={13} /></span><div><strong>MissionBriefing is working</strong><span>{researchStatus?.message || (busyMode === 'image' ? 'Analyzing your image…' : 'Preparing your answer…')}</span><i className="thinking-dots"><b /><b /><b /></i></div></div>}</div>
    <div className="composer-dock">{composer}</div>
  </section>
}

function GraphPanel(props: {
  source: Source | null; nodes: PositionedNode[]; relations: GraphRelation[]; visibleNodes: PositionedNode[]; visibleRelations: GraphRelation[]; nodeTypes: string[]; selectedNode?: PositionedNode;
  selectedRelations: GraphRelation[]; selectedNodeId: string | null; onSelectNode: (id: string) => void; search: string; setSearch: (value: string) => void; nodeType: string; setNodeType: (value: string) => void;
  zoom: number; setZoom: (value: number | ((current: number) => number)) => void; pan: { x: number; y: number }; onPanStart: (event: PointerEvent<SVGSVGElement>) => void; onPanMove: (event: PointerEvent<SVGSVGElement>) => void; onPanEnd: () => void; onFit: () => void; onCollapse: () => void; onCitationError: (value: string) => void
}) {
  const [showFilters, setShowFilters] = useState(false)
  const { source, nodes, relations, visibleNodes, visibleRelations, nodeTypes, selectedNode, selectedRelations, selectedNodeId, onSelectNode, search, setSearch, nodeType, setNodeType, zoom, setZoom, pan, onPanStart, onPanMove, onPanEnd, onFit, onCollapse } = props
  const nodeById = useMemo(() => new Map(nodes.map(node => [node.id, node])), [nodes])
  const handleWheel = (event: React.WheelEvent<SVGSVGElement>) => {
    event.preventDefault()
    setZoom(current => Math.max(.45, Math.min(2.4, current * (event.deltaY < 0 ? 1.08 : .92))))
  }
  return <section className="graph-panel"><header className="panel-topline graph-panel-heading"><div><div className="eyebrow">SOURCE STRUCTURE</div><h2>Knowledge graph <span className="graph-live-dot" /></h2></div><div className="graph-counts"><span>{nodes.length} nodes</span><i />{relations.length} relationships</div><button className="icon-button" onClick={onCollapse} title="Collapse graph panel"><PanelRightClose size={15} /></button></header>
    <div className="graph-tools"><label className="graph-search"><Search size={13} /><input value={search} onChange={event => setSearch(event.target.value)} placeholder="Find a concept" /></label><button className={`icon-button mini ${showFilters ? 'selected' : ''}`} onClick={() => setShowFilters(value => !value)} title="Filter concepts"><Filter size={14} /></button><button className="icon-button mini" onClick={() => setZoom(value => Math.max(.45, value - .15))} title="Zoom out"><ZoomOut size={14} /></button><button className="icon-button mini" onClick={() => setZoom(value => Math.min(2.4, value + .15))} title="Zoom in"><ZoomIn size={14} /></button><button className="icon-button mini" onClick={onFit} title="Fit graph to screen"><Maximize2 size={14} /></button></div>
    {showFilters && <div className="graph-filter-row"><span>Concept type</span><select value={nodeType} onChange={event => setNodeType(event.target.value)}><option value="all">All types</option>{nodeTypes.map(type => <option key={type} value={type}>{type}</option>)}</select><span className="filter-result">{visibleNodes.length} shown</span></div>}
    <div className={`graph-canvas ${!source ? 'graph-empty-canvas' : ''}`}>{source ? <svg viewBox="0 0 1200 850" onPointerDown={onPanStart} onPointerMove={onPanMove} onPointerUp={onPanEnd} onPointerCancel={onPanEnd} onWheel={handleWheel} aria-label="Interactive knowledge graph">
      <g transform={`translate(${pan.x} ${pan.y}) scale(${zoom})`}>
        {visibleRelations.map((relation, index) => {
          const from = nodeById.get(relation.source), to = nodeById.get(relation.target)
          if (!from || !to) return null
          const related = selectedNodeId && (relation.source === selectedNodeId || relation.target === selectedNodeId)
          const dimmed = selectedNodeId && !related
          return <g key={`${relation.source}-${relation.target}-${index}`} className={`graph-edge ${related ? 'related' : ''} ${dimmed ? 'dimmed' : ''}`}><line x1={from.x} y1={from.y} x2={to.x} y2={to.y} /><title>{relation.type || 'related to'}</title></g>
        })}
        {visibleNodes.map(node => {
          const queryMatch = !search || node.name.toLowerCase().includes(search.toLowerCase())
          const selected = selectedNodeId === node.id
          return <g key={node.id} data-node="true" className={`graph-node ${selected ? 'selected' : ''} ${!queryMatch ? 'search-dimmed' : ''}`} role="button" tabIndex={0} aria-label={`${node.name}, ${node.degree} connections`} onPointerDown={event => event.stopPropagation()} onClick={() => onSelectNode(node.id)} onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') onSelectNode(node.id) }}>
            <circle cx={node.x} cy={node.y} r={selected ? 17 : Math.min(13, 7 + Math.log2(node.degree + 1) * 2.2)} fill={node.color} /><text x={node.x} y={node.y + 30} textAnchor="middle">{node.name.length > 30 ? `${node.name.slice(0, 28)}…` : node.name}</text><title>{node.name}{node.type ? ` · ${node.type}` : ''}</title>
          </g>
        })}
      </g>
    </svg> : <div className="graph-empty-state"><Network size={23} /><strong>Your graph appears when you add a source</strong><span>Web research works without a document. Attach a PDF, article, spreadsheet, or presentation to map its concepts.</span></div>}<div className="graph-hint">{source ? 'Drag to pan · Scroll to zoom · Select a node to inspect' : 'Waiting for a source'}</div></div>
    {selectedNode && <section className="node-inspector"><div className="inspector-heading"><div><span className="node-type-tag" style={{ '--node-color': selectedNode.color } as React.CSSProperties}>{selectedNode.type || 'Concept'}</span><h3>{selectedNode.name}</h3></div><span>{selectedNode.degree} links</span></div>{selectedNode.description && <p>{selectedNode.description}</p>}{selectedNode.evidence && <blockquote>{Array.isArray(selectedNode.evidence) ? selectedNode.evidence[0] : selectedNode.evidence}</blockquote>}
      {!!source && !!selectedNode.source_locations?.length && <div className="inspector-locations"><span>FOUND IN</span>{selectedNode.source_locations.slice(0, 4).map((location, index) => <a key={index} href={`${source.source.startsWith('http') ? source.source : `/api/sources/${source.id}/original`}${location.page ? `#page=${location.page}` : ''}`} target="_blank" rel="noreferrer">{formatLocation(location)} <ExternalLink size={10} /></a>)}</div>}
      {!!selectedRelations.length && <div className="inspector-relations"><span>RELATIONSHIPS</span>{selectedRelations.slice(0, 4).map((relation, index) => { const otherId = relation.source === selectedNode.id ? relation.target : relation.source; const other = nodeById.get(otherId); return <button key={`${otherId}-${index}`} onClick={() => onSelectNode(otherId)}><span>{relation.type || 'related to'}</span><strong>{other?.name || 'Concept'}</strong></button> })}</div>}
    </section>}
  </section>
}

function AssetStrip(props: { assets: Asset[]; open: boolean; onToggle: () => void; onSelect: (asset: Asset) => void; source: Source | null }) {
  const { assets, open, onToggle, onSelect, source } = props
  if (!assets.length) return <section className="asset-strip no-assets"><button className="asset-strip-toggle" onClick={onToggle}><ImageIcon size={14} /><strong>Visual material</strong><span>{source ? 'No extracted images in this source' : 'Add a source to collect page visuals'}</span><ChevronDown className={open ? '' : 'rotated'} size={14} /></button></section>
  return <section className={`asset-strip ${open ? '' : 'closed'}`}><button className="asset-strip-toggle" onClick={onToggle}><ImageIcon size={14} /><strong>Visual material</strong><span>{assets.length} image{assets.length === 1 ? '' : 's'} from {source?.name}</span><ChevronDown className={open ? '' : 'rotated'} size={14} /></button>{open && <div className="asset-rail">{assets.map((asset, index) => <button className="asset-card" key={`${asset.filename}-${index}`} onClick={() => onSelect(asset)}><span className="asset-thumb"><img src={asset.url} alt={asset.alt_text || asset.filename} loading="lazy" /></span><span className="asset-meta"><strong>{asset.alt_text || asset.filename}</strong><small>{formatLocation(asset.source_location)}</small></span></button>)}</div>}</section>
}

function AssetPreview({ asset, source, onClose }: { asset: Asset; source: Source | null; onClose: () => void }) {
  const href = source?.source.startsWith('http') ? source.source : source ? `/api/sources/${source.id}/original${asset.source_location?.page ? `#page=${asset.source_location.page}` : ''}` : '#'
  return <div className="modal-backdrop asset-backdrop" onClick={onClose}><section className="asset-modal" onClick={event => event.stopPropagation()}><button className="modal-close" onClick={onClose} aria-label="Close visual preview"><X size={17} /></button><div className="asset-large"><img src={asset.url} alt={asset.alt_text || asset.filename} /></div><div className="asset-modal-meta"><div><div className="eyebrow">{formatLocation(asset.source_location)}</div><h2>{asset.alt_text || asset.filename}</h2><p>{asset.source_reference || source?.name || ''}</p></div><a href={href} target="_blank" rel="noreferrer"><ExternalLink size={14} />Open source location</a></div></section></div>
}

function FileGlyph({ filename }: { filename: string }) {
  const extension = filename.split('.').pop()?.toLowerCase()
  if (extension === 'pptx') return <Presentation size={17} />
  if (extension === 'xlsx') return <FileSpreadsheet size={17} />
  return <FileText size={17} />
}

export default App
