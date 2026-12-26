import { h } from "vue";

export default {
    props: { message: String },
    render() {
        return h("h1", this.message || "Howdy, World!");
    }
};
