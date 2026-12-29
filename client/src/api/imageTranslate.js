import axios from "axios";

const api = axios.create({ baseURL: "/api/image-translate", withCredentials: true });

export const listLangs = async () => (await api.get("/langs")).data;
export const readImageConnection = async () => (await api.get("/connection")).data;
export const saveImageConnection = async (api_key, model) =>
    (await api.put("/connection", { api_key, model })).data;
export const removeImageConnection = async () => (await api.delete("/connection")).data;
export const listWorkspace = async () => (await api.get("/workspace")).data.images;
export const uploadToWorkspace = async (file) => {
    const fd = new FormData();
    fd.append("file", file);
    return (await api.post("/workspace/upload", fd, { headers: { "Content-Type": "multipart/form-data" } })).data;
};
export const deleteWorkspaceImage = async (id) => (await api.delete(`/workspace/${id}`)).data;
export const moveImage = async (id, folder_id) => (await api.post(`/workspace/${id}/move`, { folder_id })).data;

// Folders
export const listFolders = async () => (await api.get("/folders")).data;
export const createFolder = async (name) => (await api.post("/folders", { name })).data;
export const renameFolder = async (id, name) => (await api.patch(`/folders/${id}`, { name })).data;
export const deleteFolder = async (id) => (await api.delete(`/folders/${id}`)).data;

// 每次请求保留开始时选定的来源，避免批量任务中途切换计费方式。
export const translateImage = async (image_id, target_langs, image_source) =>
    (await api.post("/translate", { image_id, target_langs, image_source }, { timeout: 300000 })).data.results;
