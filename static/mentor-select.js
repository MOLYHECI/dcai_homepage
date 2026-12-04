for (const form of document.forms) {
  const rank = form.elements.namedItem('rank') || form.elements.namedItem('requested_rank');
  const mentor = form.elements.namedItem('mentor_id') || form.elements.namedItem('mentor_rank');
  if (!rank || !mentor) continue;

  function updateMentors() {
    for (const option of mentor.options) {
      if (!option.value) continue;
      const allowed = (option.dataset.allowed || '').trim().split(' ').includes(rank.value);
      option.hidden = !allowed;
      option.disabled = !allowed;
      if (option.selected && !allowed) mentor.value = '';
    }
  }

  rank.addEventListener('change', updateMentors);
  updateMentors();
}
