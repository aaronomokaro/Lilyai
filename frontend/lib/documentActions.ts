// Delete is permanent; archive is the reversible option.
export const DELETE_CONFIRM = (name: string) =>
  `Delete “${name}” permanently?\n\n` +
  `Its content is removed from LilyAI and can't be recovered. Past answers ` +
  `keep their citations, marked “document deleted”.\n\n` +
  `To hide it but keep it, use Archive instead.`
