import { createApp } from "vue";
import App from "./App.vue";
import { installOriginTracking } from "./composables/useOrigin";
import { slideIndicator } from "./directives/slideIndicator";
import "./styles.css";

installOriginTracking();

const app = createApp(App);
// 滑动指示器全局注册：分段开关、导航、列表选中态都用 v-slide-indicator。
app.directive("slide-indicator", slideIndicator);
app.mount("#app");
