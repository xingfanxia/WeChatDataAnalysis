// Fork: upstream's message editing / backfill ("修改文字", "添加消息") calls a
// member-only API that does not exist in this fork. The entry points stay in
// the code but are hidden until the fork implements editing on local data;
// flip this switch then and replace `openLocalMessageEditor` in
// composables/chat/useChatEditing.js with the real editor.
export const LOCAL_MESSAGE_EDITING_ENABLED = false
