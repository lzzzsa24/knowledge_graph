# LightRAG 图谱前端

图谱组件和样式取自 [LightRAG `b7fc2b5`](https://github.com/HKUDS/LightRAG/tree/b7fc2b508adecd74af20af0ca5c51cfc4c78dea1/lightrag_webui)，该版本显示 `1.2.8 / 1.2.2`。许可见 [LICENSE](LICENSE)。

这个入口通过同源 iframe 挂载到「实体与关系」。`src/api/lightrag.ts` 接入已发布图谱，默认在全库搜索实体，文献筛选会将子图及证据限制到选定论文。图谱在浏览器中展开或裁剪节点。连线只有一个来源页时直接打开 PDF，有多个来源页时可在右侧按论文选择。

提交的 `../static/lightrag-graph/` 是构建产物，Python 服务启动时直接提供。修改图谱源码后，在本目录执行以下命令并一并更新静态资源。

    npm ci
    npm run build

`.npmrc` 允许使用上游锁定的 Graphology 版本。该版本与原版 React Sigma 组件一起使用，超出了其声明的 peer 版本范围。
