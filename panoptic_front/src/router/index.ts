import { createRouter, createWebHashHistory } from 'vue-router'

const router = createRouter({
  history: createWebHashHistory(import.meta.env.BASE_URL),
  routes: [
    {
      path: '/',
      name: 'home',
      component: () => import('../views/HomeView.vue')
    },
    {
      path: '/view',
      name: 'view',
      component: () => import('../views/ProjectView.vue')
    },
    {
      path: '/showcase',
      alias: '/ui',
      name: 'showcase',
      meta: { keepOnConnection: true },
      component: () => import('../views/UiShowcaseView.vue')
    }
  ]
})

export default router
