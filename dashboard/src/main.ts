import { createApp } from "vue";
import App from "./App.vue";
import { installOriginTracking } from "./composables/useOrigin";
import { slideIndicator } from "./directives/slideIndicator";
import "./styles.css";

installOriginTracking();

const app = createApp(App);
// 滑动指示器全局注册：导航下划线、时段选中框、各端概况选中框用它。
// 分段开关与列表选中态不用它——底色滑过文字会把反色的字拖成看不清。
app.directive("slide-indicator", slideIndicator);
app.mount("#app");
