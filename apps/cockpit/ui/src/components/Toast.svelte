<script>
  let { message = "" } = $props();
</script>

<div class="toast" class:show={!!message} role="status" aria-live="polite">{message}</div>
