<template>
  <Teleport to="body">
    <div
      v-if="open"
      ref="panel"
      class="ai-popover theme-scope"
      :style="style"
      role="dialog"
      :aria-label="label"
      @keydown.esc.stop="emit('close')"
    >
      <slot />
    </div>
  </Teleport>
</template>

<script setup>
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'

// A floating panel anchored to an element; closes on outside click or Escape.
const props = defineProps({
  open: Boolean,
  anchor: { type: Object, default: null },
  label: { type: String, default: '' },
  width: { type: Number, default: 300 },
  placement: { type: String, default: 'auto' } // 'auto' | 'above' | 'below'
})
const emit = defineEmits(['close'])
const panel = ref(null)
const style = ref({})

const place = () => {
  const el = props.anchor?.$el || props.anchor
  const rect = el?.getBoundingClientRect?.()
  if (!rect) return
  const width = Math.min(props.width, window.innerWidth - 24)
  const left = Math.max(12, Math.min(rect.left, window.innerWidth - width - 12))
  const spaceBelow = window.innerHeight - rect.bottom
  const above = props.placement === 'above' || (props.placement === 'auto' && spaceBelow < 340 && rect.top > spaceBelow)
  style.value = above
    ? { left: `${left}px`, bottom: `${window.innerHeight - rect.top + 6}px`, width: `${width}px`, maxHeight: `${Math.max(200, rect.top - 24)}px` }
    : { left: `${left}px`, top: `${rect.bottom + 6}px`, width: `${width}px`, maxHeight: `${Math.max(200, spaceBelow - 24)}px` }
}

const onPointerDown = (event) => {
  const el = props.anchor?.$el || props.anchor
  if (panel.value?.contains(event.target) || el?.contains?.(event.target)) return
  emit('close')
}

const onResize = () => place()

watch(() => props.open, async (open) => {
  if (typeof document === 'undefined') return
  if (open) {
    place()
    await nextTick()
    document.addEventListener('pointerdown', onPointerDown, true)
    window.addEventListener('resize', onResize)
    panel.value?.querySelector('input, button, [tabindex]')?.focus?.()
  } else {
    document.removeEventListener('pointerdown', onPointerDown, true)
    window.removeEventListener('resize', onResize)
  }
}, { immediate: true })

onBeforeUnmount(() => {
  if (typeof document === 'undefined') return
  document.removeEventListener('pointerdown', onPointerDown, true)
  window.removeEventListener('resize', onResize)
})

defineExpose({ place })
</script>

<style scoped>
.ai-popover {
  position: fixed; z-index: 25000; display: flex; flex-direction: column; overflow: hidden;
  border: 1px solid var(--app-border); border-radius: 8px; background: var(--app-surface-bg);
  box-shadow: 0 12px 32px rgb(0 0 0 / .14), 0 1px 3px rgb(0 0 0 / .06);
  color: var(--app-text-primary); font-size: 13px;
}
</style>
